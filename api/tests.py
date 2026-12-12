from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import AuditLog, Comment, Document, DocumentVersion, Tag, User, Workspace, WorkspaceMember


class CollabDocsApiTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner", email="owner@example.com", password="StrongPass123!"
        )
        self.collaborator = User.objects.create_user(
            username="collaborator", email="collaborator@example.com", password="StrongPass123!"
        )
        self.client.force_authenticate(self.owner)

    def test_openapi_schema_and_swagger_ui_are_available(self):
        self.client.force_authenticate(user=None)

        schema = self.client.get(reverse("schema"))
        docs = self.client.get(reverse("swagger-ui"))

        self.assertEqual(schema.status_code, status.HTTP_200_OK)
        self.assertIn("openapi", schema.data)
        self.assertEqual(docs.status_code, status.HTTP_200_OK)
        self.assertContains(docs, 'id="swagger-ui"')

    def test_all_required_api_operations(self):
        created_user = self.client.post(
            reverse("user-list"),
            {
                "username": "api-user",
                "email": "api-user@example.com",
                "password": "StrongPass123!",
            },
            format="json",
        )
        self.assertEqual(created_user.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            self.client.get(reverse("user-detail", args=[created_user.data["id"]])).status_code,
            status.HTTP_200_OK,
        )

        created_workspace = self.client.post(
            reverse("workspace-list"), {"name": "Required operations"}, format="json"
        )
        self.assertEqual(created_workspace.status_code, status.HTTP_201_CREATED)
        workspace_id = created_workspace.data["id"]
        workspace_url = reverse("workspace-detail", args=[workspace_id])
        self.assertEqual(self.client.get(workspace_url).status_code, status.HTTP_200_OK)

        members_url = reverse("workspace-members", args=[workspace_id])
        invited = self.client.post(
            members_url,
            {"user_id": str(self.collaborator.pk), "role": WorkspaceMember.Role.EDITOR},
            format="json",
        )
        self.assertEqual(invited.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.client.get(members_url).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.get(reverse("workspace-summary", args=[workspace_id])).status_code,
            status.HTTP_200_OK,
        )

        tag_response = self.client.post(
            reverse("tag-list"), {"name": "operations"}, format="json"
        )
        self.assertEqual(tag_response.status_code, status.HTTP_201_CREATED)
        document_response = self.client.post(
            reverse("document-list"),
            {
                "workspace": workspace_id,
                "title": "Operations guide",
                "content": "first version",
                "status": Document.Status.DRAFT,
                "tags": [],
            },
            format="json",
        )
        self.assertEqual(document_response.status_code, status.HTTP_201_CREATED)
        document_id = document_response.data["id"]
        document_url = reverse("document-detail", args=[document_id])
        self.assertEqual(
            self.client.put(
                document_url,
                {
                    "workspace": workspace_id,
                    "title": "Operations guide",
                    "content": "updated version",
                    "status": Document.Status.PUBLISHED,
                    "tags": [],
                },
                format="json",
            ).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(self.client.get(reverse("document-list")).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.get(reverse("document-versions", args=[document_id])).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.get(reverse("document-stats", args=[document_id])).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.post(
                reverse("document-tags", args=[document_id]),
                {"tag_ids": [str(tag_response.data["id"])]},
                format="json",
            ).status_code,
            status.HTTP_200_OK,
        )

        self.assertEqual(
            self.client.post(
                reverse("comment-list"),
                {"document": document_id, "content": "Review this.", "parent": None},
                format="json",
            ).status_code,
            status.HTTP_201_CREATED,
        )
        self.assertEqual(
            self.client.get(reverse("comment-list"), {"document": document_id}).status_code,
            status.HTTP_200_OK,
        )
        audit_logs = self.client.get(
            reverse("audit-log-list"),
            {
                "actor": str(self.owner.pk),
                "from": "2000-01-01T00:00:00Z",
                "to": "2100-01-01T00:00:00Z",
            },
        )
        self.assertEqual(audit_logs.status_code, status.HTTP_200_OK)

    def test_workspace_creation_adds_admin_member_and_audit_log_atomically(self):
        response = self.client.post(
            reverse("workspace-list"), {"name": "Engineering"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        workspace = Workspace.objects.get(pk=response.data["id"])
        self.assertTrue(
            WorkspaceMember.objects.filter(
                workspace=workspace, user=self.owner, role=WorkspaceMember.Role.ADMIN
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                object_id=str(workspace.pk), model_name="Workspace", action="created"
            ).exists()
        )

    def test_duplicate_workspace_member_returns_conflict(self):
        workspace = Workspace.objects.create(owner=self.owner, name="Design")
        WorkspaceMember.objects.create(
            workspace=workspace, user=self.owner, role=WorkspaceMember.Role.ADMIN
        )
        url = reverse("workspace-members", args=[workspace.pk])
        payload = {"user_id": str(self.collaborator.pk), "role": WorkspaceMember.Role.EDITOR}

        first_response = self.client.post(url, payload, format="json")
        duplicate_response = self.client.post(url, payload, format="json")

        self.assertEqual(first_response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(duplicate_response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("already a member", duplicate_response.data["message"])

    def test_document_create_and_update_each_write_a_version_and_audit_record(self):
        workspace = Workspace.objects.create(owner=self.owner, name="Product")
        WorkspaceMember.objects.create(
            workspace=workspace, user=self.owner, role=WorkspaceMember.Role.ADMIN
        )
        url = reverse("document-list")

        created = self.client.post(
            url,
            {"workspace": str(workspace.pk), "title": "Roadmap", "content": "v1"},
            format="json",
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        document_id = created.data["id"]
        document_url = reverse("document-detail", args=[document_id])
        updated = self.client.put(
            document_url,
            {
                "workspace": str(workspace.pk),
                "title": "Roadmap",
                "content": "v2",
                "status": Document.Status.PUBLISHED,
                "tags": [],
            },
            format="json",
        )

        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        versions = DocumentVersion.objects.filter(document_id=document_id).order_by("version_number")
        self.assertEqual(list(versions.values_list("version_number", flat=True)), [1, 2])
        self.assertEqual(list(versions.values_list("content", flat=True)), ["v1", "v2"])
        stats = self.client.get(reverse("document-stats", args=[document_id]))
        self.assertEqual(stats.status_code, status.HTTP_200_OK)
        self.assertEqual(stats.data["version_count"], 2)
        self.assertEqual(stats.data["contributor_count"], 1)
        self.assertEqual(
            list(
                AuditLog.objects.filter(object_id=document_id, model_name="Document")
                .order_by("timestamp")
                .values_list("action", flat=True)
            ),
            ["created", "updated"],
        )

    def test_workspace_summary_returns_counts(self):
        workspace = Workspace.objects.create(owner=self.owner, name="Planning")
        WorkspaceMember.objects.create(
            workspace=workspace, user=self.owner, role=WorkspaceMember.Role.ADMIN
        )

        response = self.client.get(reverse("workspace-summary", args=[workspace.pk]))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["member_count"], 1)
        self.assertEqual(response.data["document_count"], 0)
        self.assertEqual(response.data["comment_count"], 0)

    def test_document_search_combines_title_and_content_filters(self):
        workspace = Workspace.objects.create(owner=self.owner, name="Research")
        WorkspaceMember.objects.create(
            workspace=workspace, user=self.owner, role=WorkspaceMember.Role.ADMIN
        )
        Document.objects.create(
            workspace=workspace, created_by=self.owner, title="Search", content="unrelated"
        )
        Document.objects.create(
            workspace=workspace, created_by=self.owner, title="Other", content="needle in content"
        )

        response = self.client.get(reverse("document-list"), {"search": "needle"})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["title"], "Other")

    def test_comment_thread_and_document_tag_actions(self):
        workspace = Workspace.objects.create(owner=self.owner, name="Collaboration")
        WorkspaceMember.objects.create(
            workspace=workspace, user=self.owner, role=WorkspaceMember.Role.ADMIN
        )
        document = Document.objects.create(
            workspace=workspace, created_by=self.owner, title="Spec", content="text"
        )
        parent = Comment.objects.create(document=document, author=self.owner, content="Question?")
        child = Comment.objects.create(
            document=document, author=self.owner, parent=parent, content="Answer."
        )
        tag = Tag.objects.create(name="python")

        replies = self.client.get(reverse("comment-replies", args=[parent.pk]))
        tagged = self.client.post(
            reverse("document-tags", args=[document.pk]),
            {"tag_ids": [str(tag.pk)]},
            format="json",
        )

        self.assertEqual(replies.status_code, status.HTTP_200_OK)
        self.assertEqual(replies.data[0]["id"], str(child.pk))
        self.assertEqual(tagged.status_code, status.HTTP_200_OK)
        self.assertTrue(document.tags.filter(pk=tag.pk).exists())
