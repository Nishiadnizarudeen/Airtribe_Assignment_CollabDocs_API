from django.db import IntegrityError, transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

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


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8, required=True)

    class Meta:
        model = User
        fields = ["id", "username", "email", "first_name", "last_name", "password", "date_joined"]
        read_only_fields = ["id", "date_joined"]

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def create(self, validated_data):
        password = validated_data.pop("password")
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if password:
            instance.set_password(password)
        instance.save()
        return instance


class WorkspaceMemberSerializer(serializers.ModelSerializer):
    user_id = serializers.PrimaryKeyRelatedField(
        source="user", queryset=User.objects.all(), write_only=True
    )
    user = serializers.SerializerMethodField()

    class Meta:
        model = WorkspaceMember
        fields = ["id", "user", "user_id", "role", "joined_at"]
        read_only_fields = ["id", "joined_at"]
        validators = []

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_user(self, instance) -> dict[str, str]:
        return {
            "id": str(instance.user_id),
            "username": instance.user.username,
            "email": instance.user.email,
        }

    def validate_role(self, value):
        if value not in WorkspaceMember.Role.values:
            raise serializers.ValidationError("Role must be admin, editor, or viewer.")
        return value


class WorkspaceSerializer(serializers.ModelSerializer):
    owner = serializers.SerializerMethodField()
    member_count = serializers.SerializerMethodField()
    document_count = serializers.SerializerMethodField()

    class Meta:
        model = Workspace
        fields = [
            "id", "name", "owner", "is_active", "member_count",
            "document_count", "created_at",
        ]
        read_only_fields = ["id", "owner", "member_count", "document_count", "created_at"]

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_owner(self, instance) -> dict[str, str]:
        return {"id": str(instance.owner_id), "username": instance.owner.username}

    def get_member_count(self, instance) -> int:
        if hasattr(instance, "member_total"):
            return instance.member_total
        return instance.members.count()

    def get_document_count(self, instance) -> int:
        if hasattr(instance, "document_total"):
            return instance.document_total
        return instance.documents.count()

    def validate_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Workspace name cannot be blank.")
        return value.strip()

    def create(self, validated_data):
        user = self.context["request"].user
        with transaction.atomic():
            workspace = Workspace.objects.create(owner=user, **validated_data)
            try:
                WorkspaceMember.objects.create(
                    workspace=workspace, user=user, role=WorkspaceMember.Role.ADMIN
                )
            except IntegrityError:
                raise serializers.ValidationError(
                    {"member": "The workspace owner is already a member."}
                )
            from .models import AuditLog

            AuditLog.objects.create(
                actor=user,
                action="created",
                model_name="Workspace",
                object_id=str(workspace.pk),
            )
        return workspace


class DocumentSerializer(serializers.ModelSerializer):
    created_by = serializers.SerializerMethodField()
    workspace_name = serializers.CharField(source="workspace.name", read_only=True)
    comment_count = serializers.IntegerField(read_only=True)
    version_count = serializers.IntegerField(read_only=True)
    tags = serializers.PrimaryKeyRelatedField(queryset=Tag.objects.all(), many=True, required=False)

    class Meta:
        model = Document
        fields = [
            "id", "workspace", "workspace_name", "created_by", "title", "content",
            "status", "tags", "comment_count", "version_count", "updated_at",
        ]
        read_only_fields = ["id", "created_by", "workspace_name", "comment_count", "version_count",
                            "updated_at"]

    def validate_title(self, value):
        if not value.strip():
            raise serializers.ValidationError("Document title cannot be blank.")
        return value.strip()

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_created_by(self, instance):
        if not instance.created_by_id:
            return None
        return {"id": str(instance.created_by_id), "username": instance.created_by.username}

    def validate(self, attrs):
        workspace = attrs.get("workspace", getattr(self.instance, "workspace", None))
        request = self.context.get("request")
        if workspace and request and request.user.is_authenticated:
            if not WorkspaceMember.objects.filter(workspace=workspace, user=request.user).exists():
                raise serializers.ValidationError(
                    {"workspace": "You must be a workspace member to use this workspace."}
                )
        return attrs


class DocumentVersionSerializer(serializers.ModelSerializer):
    saved_by = serializers.SerializerMethodField()

    class Meta:
        model = DocumentVersion
        fields = ["id", "version_number", "content", "saved_by", "saved_at"]

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_saved_by(self, instance):
        if not instance.saved_by_id:
            return None
        return {"id": str(instance.saved_by_id), "username": instance.saved_by.username}


class CommentSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    document_title = serializers.CharField(source="document.title", read_only=True)

    class Meta:
        model = Comment
        fields = [
            "id", "document", "document_title", "author", "parent", "content", "created_at",
        ]
        read_only_fields = ["id", "author", "document_title", "created_at"]

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_author(self, instance):
        if not instance.author_id:
            return None
        return {"id": str(instance.author_id), "username": instance.author.username}

    def validate(self, attrs):
        document = attrs.get("document", getattr(self.instance, "document", None))
        parent = attrs.get("parent", getattr(self.instance, "parent", None))
        if parent and document and parent.document_id != document.pk:
            raise serializers.ValidationError({"parent": "A reply must belong to the same document."})
        if not attrs.get("content", getattr(self.instance, "content", "")).strip():
            raise serializers.ValidationError({"content": "Comment content cannot be blank."})
        return attrs


class TagSerializer(serializers.ModelSerializer):
    document_count = serializers.SerializerMethodField()

    class Meta:
        model = Tag
        fields = ["id", "name", "document_count"]
        read_only_fields = ["id", "document_count"]

    def get_document_count(self, instance) -> int:
        if hasattr(instance, "document_total"):
            return instance.document_total
        return instance.documents.count()

    def validate_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Tag name cannot be blank.")
        return value.strip().lower()


class AuditLogSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = [
            "id", "actor", "action", "model_name", "object_id", "timestamp",
        ]

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_actor(self, instance):
        if not instance.actor:
            return None
        return {"id": str(instance.actor_id), "username": instance.actor.username}
