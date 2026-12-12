from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils.dateparse import parse_datetime
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from .models import (
    AuditLog,
    Comment,
    Document,
    DocumentVersion,
    Tag,
    User,
    Workspace,
    WorkspaceMember,
)
from .serializers import (
    AuditLogSerializer,
    CommentSerializer,
    DocumentSerializer,
    DocumentVersionSerializer,
    TagSerializer,
    UserSerializer,
    WorkspaceMemberSerializer,
    WorkspaceSerializer,
)


def workspace_role(user, workspace_id):
    return WorkspaceMember.objects.filter(workspace_id=workspace_id, user=user).values_list("role", flat=True).first()


def require_role(user, workspace_id, roles):
    role = workspace_role(user, workspace_id)
    if role is None:
        raise PermissionDenied("You do not have access to this workspace.")
    if role not in roles:
        raise PermissionDenied("Your workspace role does not allow this action.")
    return role


def parse_csv_ids(value):
    return [part.strip() for part in value.split(",") if part.strip()]


def apply_datetime_filters(queryset, request, field):
    for parameter, lookup in (("from", "gte"), ("to", "lte")):
        value = request.query_params.get(parameter)
        if value:
            parsed = parse_datetime(value)
            if parsed is None:
                from rest_framework.exceptions import ValidationError

                raise ValidationError({parameter: "Use an ISO-8601 datetime."})
            queryset = queryset.filter(**{f"{field}__{lookup}": parsed})
    return queryset


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer

    def get_permissions(self):
        if self.action == "create":
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = User.objects.all().order_by("username")
        query = self.request.query_params.get("search")
        if query:
            queryset = queryset.filter(
                Q(username__icontains=query) | Q(email__icontains=query)
            )
        user_ids = self.request.query_params.get("ids")
        if user_ids:
            queryset = queryset.filter(id__in=parse_csv_ids(user_ids))
        return apply_datetime_filters(queryset, self.request, "date_joined")

    def perform_update(self, serializer):
        if serializer.instance.pk != self.request.user.pk:
            raise PermissionDenied("You can only update your own account.")
        serializer.save()

    def perform_destroy(self, instance):
        if instance.pk != self.request.user.pk:
            raise PermissionDenied("You can only delete your own account.")
        instance.delete()


class WorkspaceViewSet(viewsets.ModelViewSet):
    serializer_class = WorkspaceSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Workspace.objects.none()
        workspace_ids = WorkspaceMember.objects.filter(
            user=self.request.user, workspace__is_active=True
        ).values_list("workspace_id", flat=True)
        queryset = Workspace.objects.filter(pk__in=workspace_ids).select_related("owner").annotate(
            member_total=Count("members", distinct=True),
            document_total=Count("documents", distinct=True),
        ).order_by("created_at", "pk")
        name = self.request.query_params.get("name")
        if name:
            queryset = queryset.filter(name__icontains=name)
        ids = self.request.query_params.get("ids")
        if ids:
            queryset = queryset.filter(pk__in=parse_csv_ids(ids))
        return apply_datetime_filters(queryset, self.request, "created_at")

    def perform_update(self, serializer):
        require_role(self.request.user, serializer.instance.pk, [WorkspaceMember.Role.ADMIN])
        serializer.save()

    def perform_destroy(self, instance):
        require_role(self.request.user, instance.pk, [WorkspaceMember.Role.ADMIN])
        instance.delete()

    @action(detail=True, methods=["get", "post", "delete"], url_path="members")
    def members(self, request, pk=None):
        workspace = self.get_object()
        if request.method == "GET":
            queryset = workspace.members.select_related("user").all()
            return Response(WorkspaceMemberSerializer(queryset, many=True).data)

        require_role(request.user, workspace.pk, [WorkspaceMember.Role.ADMIN])
        if request.method == "POST":
            serializer = WorkspaceMemberSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                with transaction.atomic():
                    member = serializer.save(workspace=workspace)
                    AuditLog.objects.create(
                        actor=request.user,
                        action="member_added",
                        model_name="WorkspaceMember",
                        object_id=str(member.pk),
                    )
            except IntegrityError:
                return Response(
                    {"message": "This user is already a member of the workspace."},
                    status=status.HTTP_409_CONFLICT,
                )
            return Response(
                WorkspaceMemberSerializer(member).data, status=status.HTTP_201_CREATED
            )

        user_id = request.query_params.get("user_id")
        if not user_id:
            return Response({"message": "user_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            member = workspace.members.get(user_id=user_id)
        except WorkspaceMember.DoesNotExist as exc:
            raise NotFound("Workspace member was not found.") from exc
        if member.user_id == workspace.owner_id:
            return Response({"message": "The workspace owner cannot be removed."}, status=400)
        with transaction.atomic():
            member_id = str(member.pk)
            member.delete()
            AuditLog.objects.create(
                actor=request.user,
                action="member_removed",
                model_name="WorkspaceMember",
                object_id=member_id,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"], url_path="summary")
    def summary(self, request, pk=None):
        workspace = self.get_object()
        counts = workspace.documents.aggregate(
            document_count=Count("id", distinct=True),
            comment_count=Count("comments", distinct=True),
        )
        return Response(
            {
                "workspace_id": str(workspace.pk),
                "workspace_name": workspace.name,
                "member_count": workspace.members.count(),
                **counts,
            }
        )


class DocumentViewSet(viewsets.ModelViewSet):
    serializer_class = DocumentSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Document.objects.none()
        workspace_ids = WorkspaceMember.objects.filter(user=self.request.user).values_list(
            "workspace_id", flat=True
        )
        queryset = Document.objects.filter(workspace_id__in=workspace_ids).select_related(
            "workspace", "created_by"
        ).prefetch_related("tags").annotate(
            comment_count=Count("comments", distinct=True),
            version_count=Count("versions", distinct=True),
        ).order_by("updated_at", "pk")
        title = self.request.query_params.get("title")
        if title:
            queryset = queryset.filter(title__icontains=title)
        search = self.request.query_params.get("search")
        if search:
            queryset = queryset.filter(Q(title__icontains=search) | Q(content__icontains=search))
        statuses = self.request.query_params.get("status")
        if statuses:
            queryset = queryset.filter(status__in=parse_csv_ids(statuses))
        workspace = self.request.query_params.get("workspace")
        if workspace:
            queryset = queryset.filter(workspace_id__in=parse_csv_ids(workspace))
        tag = self.request.query_params.get("tag")
        if tag:
            queryset = queryset.filter(tags__name__icontains=tag)
        return apply_datetime_filters(queryset.distinct(), self.request, "updated_at")

    def perform_create(self, serializer):
        workspace = serializer.validated_data["workspace"]
        require_role(
            self.request.user,
            workspace.pk,
            [WorkspaceMember.Role.ADMIN, WorkspaceMember.Role.EDITOR],
        )
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        require_role(
            self.request.user,
            serializer.instance.workspace_id,
            [WorkspaceMember.Role.ADMIN, WorkspaceMember.Role.EDITOR],
        )
        serializer.save()

    def perform_destroy(self, instance):
        require_role(self.request.user, instance.workspace_id, [WorkspaceMember.Role.ADMIN])
        instance.delete()

    @action(detail=True, methods=["get"], url_path="versions")
    def versions(self, request, pk=None):
        document = self.get_object()
        versions = document.versions.select_related("saved_by").all()
        return Response(DocumentVersionSerializer(versions, many=True).data)

    @action(detail=True, methods=["get"], url_path="stats")
    def stats(self, request, pk=None):
        document = self.get_object()
        stats = document.versions.aggregate(
            version_count=Count("id", distinct=True),
            comment_count=Count("document__comments", distinct=True),
            contributor_count=Count("saved_by", distinct=True),
        )
        return Response({"document_id": str(document.pk), **stats})

    @action(detail=True, methods=["post", "delete"], url_path="tags")
    def tags(self, request, pk=None):
        document = self.get_object()
        require_role(
            request.user,
            document.workspace_id,
            [WorkspaceMember.Role.ADMIN, WorkspaceMember.Role.EDITOR],
        )
        tag_ids = request.data.get("tag_ids", [])
        if not isinstance(tag_ids, list) or not tag_ids:
            return Response({"message": "tag_ids must be a non-empty list."}, status=400)
        tags = list(Tag.objects.filter(pk__in=tag_ids))
        if len(tags) != len(set(tag_ids)):
            return Response({"message": "One or more tags were not found."}, status=404)
        with transaction.atomic():
            if request.method == "POST":
                document.tags.add(*tags)
                action_name = "tags_added"
            else:
                document.tags.remove(*tags)
                action_name = "tags_removed"
            AuditLog.objects.create(
                actor=request.user,
                action=action_name,
                model_name="Document",
                object_id=str(document.pk),
            )
        return Response(DocumentSerializer(document, context={"request": request}).data)


class CommentViewSet(viewsets.ModelViewSet):
    serializer_class = CommentSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Comment.objects.none()
        visible_document_ids = Document.objects.filter(
            workspace__members__user=self.request.user
        ).values_list("id", flat=True)
        queryset = Comment.objects.filter(document_id__in=visible_document_ids).select_related(
            "document", "document__workspace", "author", "parent"
        ).order_by("created_at", "pk")
        document = self.request.query_params.get("document")
        if document:
            queryset = queryset.filter(document_id__in=parse_csv_ids(document))
        text = self.request.query_params.get("search")
        if text:
            queryset = queryset.filter(content__icontains=text)
        return apply_datetime_filters(queryset, self.request, "created_at")

    def perform_create(self, serializer):
        document = serializer.validated_data["document"]
        require_role(
            self.request.user,
            document.workspace_id,
            [WorkspaceMember.Role.ADMIN, WorkspaceMember.Role.EDITOR, WorkspaceMember.Role.VIEWER],
        )
        serializer.save(author=self.request.user)

    def perform_update(self, serializer):
        comment = serializer.instance
        if comment.author_id != self.request.user.pk:
            require_role(self.request.user, comment.document.workspace_id, [WorkspaceMember.Role.ADMIN])
        serializer.save()

    def perform_destroy(self, instance):
        if instance.author_id != self.request.user.pk:
            require_role(self.request.user, instance.document.workspace_id, [WorkspaceMember.Role.ADMIN])
        instance.delete()

    @action(detail=True, methods=["get"], url_path="replies")
    def replies(self, request, pk=None):
        comment = self.get_object()
        queryset = comment.replies.select_related("author", "document", "document__workspace")
        return Response(CommentSerializer(queryset, many=True).data)


class TagViewSet(viewsets.ModelViewSet):
    serializer_class = TagSerializer
    queryset = Tag.objects.all()

    def get_queryset(self):
        queryset = Tag.objects.annotate(document_total=Count("documents", distinct=True)).order_by("name")
        name = self.request.query_params.get("name")
        if name:
            queryset = queryset.filter(name__icontains=name)
        ids = self.request.query_params.get("ids")
        if ids:
            queryset = queryset.filter(pk__in=parse_csv_ids(ids))
        return queryset

    def perform_create(self, serializer):
        try:
            serializer.save()
        except IntegrityError as exc:
            from rest_framework.exceptions import ValidationError

            raise ValidationError({"name": "A tag with this name already exists."}) from exc


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AuditLogSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return AuditLog.objects.none()
        queryset = AuditLog.objects.filter(
            actor=self.request.user
        ).select_related("actor")
        actions = self.request.query_params.get("action")
        if actions:
            queryset = queryset.filter(action__in=parse_csv_ids(actions))
        actor_id = self.request.query_params.get("actor")
        if actor_id:
            if not self.request.user.is_superuser and actor_id != str(self.request.user.pk):
                raise PermissionDenied("You may only view your own audit logs.")
            queryset = queryset.filter(actor_id=actor_id)
        model_name = self.request.query_params.get("model")
        if model_name:
            queryset = queryset.filter(model_name__icontains=model_name)
        return apply_datetime_filters(queryset, self.request, "timestamp")
