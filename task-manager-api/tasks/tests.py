from datetime import date
from unittest import mock

from django.test import override_settings
from rest_framework.test import APITestCase

from . import ai
from .idempotency import clear_store
from .models import Task


def assert_error_shape(test, response, status_code, code=None):
    test.assertEqual(response.status_code, status_code, response.content)
    body = response.json()
    test.assertEqual(set(body.keys()), {"error"})
    test.assertIsInstance(body["error"]["code"], str)
    test.assertIsInstance(body["error"]["message"], str)
    test.assertIsInstance(body["error"]["details"], list)
    if code:
        test.assertEqual(body["error"]["code"], code)
    return body["error"]


class BaseTestCase(APITestCase):
    def setUp(self):
        clear_store()

    def make_task(self, **kwargs):
        data = {"title": "Pay rent", "description": "Monthly rent"}
        data.update(kwargs)
        return Task.objects.create(**data)


class CrudTests(BaseTestCase):
    def test_create_returns_201_with_defaults(self):
        response = self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["priority"], "medium")
        self.assertFalse(response.data["completed"])
        self.assertIsNone(response.data["due_date"])

    def test_list_retrieve_update_delete(self):
        task = self.make_task()
        self.assertEqual(self.client.get("/api/tasks/").status_code, 200)
        self.assertEqual(self.client.get(f"/api/tasks/{task.id}/").data["title"], "Pay rent")

        response = self.client.patch(f"/api/tasks/{task.id}/", {"completed": True}, format="json")
        self.assertTrue(response.data["completed"])

        response = self.client.put(
            f"/api/tasks/{task.id}/",
            {"title": "New", "description": "Desc", "priority": "high"},
            format="json",
        )
        self.assertEqual(response.data["priority"], "high")

        self.assertEqual(self.client.delete(f"/api/tasks/{task.id}/").status_code, 204)
        self.assertFalse(Task.objects.filter(id=task.id).exists())

    def test_unknown_id_returns_404_shape(self):
        for method in ("get", "put", "patch", "delete"):
            response = getattr(self.client, method)("/api/tasks/99999/", {}, format="json")
            assert_error_shape(self, response, 404, "NOT_FOUND")


class ValidationTests(BaseTestCase):
    def post(self, data):
        return self.client.post("/api/tasks/", data, format="json")

    def test_empty_title_and_description(self):
        error = assert_error_shape(self, self.post({"title": "  ", "description": ""}), 400, "VALIDATION_ERROR")
        fields = {d["field"]: d["issue"] for d in error["details"]}
        self.assertEqual(fields["title"], "must not be empty")
        self.assertEqual(fields["description"], "must not be empty")

    def test_completed_must_be_boolean(self):
        response = self.post({"title": "A", "description": "B", "completed": "yes"})
        error = assert_error_shape(self, response, 400, "VALIDATION_ERROR")
        self.assertEqual(error["details"][0]["field"], "completed")

    def test_impossible_date_rejected(self):
        response = self.post({"title": "A", "description": "B", "due_date": "2026-02-30"})
        error = assert_error_shape(self, response, 400, "VALIDATION_ERROR")
        self.assertEqual(error["details"][0]["field"], "due_date")

    def test_wrong_date_format_rejected(self):
        response = self.post({"title": "A", "description": "B", "due_date": "30/12/2026"})
        assert_error_shape(self, response, 400, "VALIDATION_ERROR")

    def test_invalid_priority(self):
        response = self.post({"title": "A", "description": "B", "priority": "urgent"})
        error = assert_error_shape(self, response, 400, "VALIDATION_ERROR")
        self.assertEqual(error["details"][0]["issue"], "must be one of low, medium, high")

    def test_invalid_json(self):
        response = self.client.post("/api/tasks/", "{bad json", content_type="application/json")
        assert_error_shape(self, response, 400, "INVALID_JSON")


class FromTextTests(BaseTestCase):
    def test_creates_structured_task(self):
        response = self.client.post(
            "/api/tasks/from-text/",
            {"text": "Remind me to pay rent on the 1st of every month"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["title"], "Pay rent")
        self.assertEqual(response.data["recurrence"], "monthly")
        self.assertTrue(response.data["due_date"].endswith("-01"))

    def test_empty_text_is_400(self):
        response = self.client.post("/api/tasks/from-text/", {"text": ""}, format="json")
        assert_error_shape(self, response, 400, "VALIDATION_ERROR")

    def test_bad_parser_output_is_502_and_saves_nothing(self):
        bad = lambda text, today: {"title": "", "description": text, "due_date": None}
        with mock.patch.object(ai, "parse_task_text", bad):
            response = self.client.post("/api/tasks/from-text/", {"text": "Something"}, format="json")
        assert_error_shape(self, response, 502, "PARSER_OUTPUT_INVALID")
        self.assertEqual(Task.objects.count(), 0)

    def test_parser_exception_is_502(self):
        def boom(text, today):
            raise RuntimeError("parser crashed")
        with mock.patch.object(ai, "parse_task_text", boom):
            response = self.client.post("/api/tasks/from-text/", {"text": "Something"}, format="json")
        assert_error_shape(self, response, 502, "PARSER_FAILED")
        self.assertEqual(Task.objects.count(), 0)

    @override_settings(TASK_PARSER="llm", LLM_API_KEY=None)
    def test_missing_llm_key_is_503(self):
        response = self.client.post("/api/tasks/from-text/", {"text": "Call mom"}, format="json")
        assert_error_shape(self, response, 503, "LLM_UNAVAILABLE")


class SubtaskTests(BaseTestCase):
    def test_create_and_list_subtasks(self):
        parent = self.make_task()
        response = self.client.post(
            f"/api/tasks/{parent.id}/subtasks/", {"title": "Transfer money", "description": "UPI"}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["parent"], parent.id)
        response = self.client.get(f"/api/tasks/{parent.id}/subtasks/")
        self.assertEqual(response.data["count"], 1)

    def test_subtask_of_subtask_is_400(self):
        parent = self.make_task()
        child = self.make_task(parent=parent)
        response = self.client.post(
            f"/api/tasks/{child.id}/subtasks/", {"title": "x", "description": "y"}, format="json"
        )
        assert_error_shape(self, response, 400, "SUBTASK_NESTING_NOT_ALLOWED")
        response = self.client.post(f"/api/tasks/{child.id}/breakdown/", {}, format="json")
        assert_error_shape(self, response, 400, "SUBTASK_NESTING_NOT_ALLOWED")

    def test_breakdown_splits_title(self):
        parent = self.make_task(title="Buy milk, eggs and bread")
        response = self.client.post(f"/api/tasks/{parent.id}/breakdown/", {}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(len(response.data["subtasks"]), 3)
        self.assertEqual(parent.subtasks.count(), 3)

    def test_breakdown_with_one_bad_item_saves_none(self):
        parent = self.make_task()
        bad = lambda task: [{"title": "ok", "description": "ok"}, {"title": "", "description": "x"}]
        with mock.patch.object(ai, "break_down_task", bad):
            response = self.client.post(f"/api/tasks/{parent.id}/breakdown/", {}, format="json")
        assert_error_shape(self, response, 502, "BREAKDOWN_OUTPUT_INVALID")
        self.assertEqual(parent.subtasks.count(), 0)

    def test_delete_parent_cascades(self):
        parent = self.make_task()
        self.make_task(parent=parent)
        self.make_task(parent=parent)
        self.client.delete(f"/api/tasks/{parent.id}/")
        self.assertEqual(Task.objects.count(), 0)


class IdempotencyTests(BaseTestCase):
    def test_same_key_same_body_creates_one_row(self):
        body = {"title": "A", "description": "B"}
        first = self.client.post("/api/tasks/", body, format="json", HTTP_IDEMPOTENCY_KEY="k1")
        second = self.client.post("/api/tasks/", body, format="json", HTTP_IDEMPOTENCY_KEY="k1")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(Task.objects.count(), 1)

    def test_same_key_different_body_is_422(self):
        self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json", HTTP_IDEMPOTENCY_KEY="k2")
        response = self.client.post(
            "/api/tasks/", {"title": "C", "description": "D"}, format="json", HTTP_IDEMPOTENCY_KEY="k2"
        )
        assert_error_shape(self, response, 422, "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(Task.objects.count(), 1)

    def test_failed_request_is_not_stored(self):
        bad = self.client.post("/api/tasks/", {"title": "", "description": "B"}, format="json", HTTP_IDEMPOTENCY_KEY="k3")
        self.assertEqual(bad.status_code, 400)
        good = self.client.post("/api/tasks/", {"title": "A", "description": "B"}, format="json", HTTP_IDEMPOTENCY_KEY="k3")
        self.assertEqual(good.status_code, 201)

    def test_from_text_replay_does_not_call_parser_again(self):
        body = {"text": "Call mom tomorrow"}
        self.client.post("/api/tasks/from-text/", body, format="json", HTTP_IDEMPOTENCY_KEY="k4")
        with mock.patch.object(ai, "parse_task_text") as parser:
            response = self.client.post("/api/tasks/from-text/", body, format="json", HTTP_IDEMPOTENCY_KEY="k4")
            parser.assert_not_called()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Task.objects.count(), 1)

    def test_breakdown_replay_creates_no_duplicates(self):
        parent = self.make_task(title="Wash car and clean room")
        url = f"/api/tasks/{parent.id}/breakdown/"
        self.client.post(url, {}, format="json", HTTP_IDEMPOTENCY_KEY="k5")
        self.client.post(url, {}, format="json", HTTP_IDEMPOTENCY_KEY="k5")
        self.assertEqual(parent.subtasks.count(), 2)


class ListingTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        for i in range(12):
            self.make_task(title=f"Task {i}", description="Weekly chore", priority="high" if i % 2 else "low",
                           completed=i < 4)
        self.make_task(title="Pay rent", description="house", priority="high")

    def test_pagination_page_size_10(self):
        response = self.client.get("/api/tasks/")
        self.assertEqual(response.data["count"], 13)
        self.assertEqual(len(response.data["results"]), 10)
        self.assertEqual(len(self.client.get("/api/tasks/?page=2").data["results"]), 3)

    def test_filters_search_ordering(self):
        self.assertEqual(self.client.get("/api/tasks/?completed=true").data["count"], 4)
        self.assertEqual(self.client.get("/api/tasks/?priority=high").data["count"], 7)
        self.assertEqual(self.client.get("/api/tasks/?search=rent").data["count"], 1)
        response = self.client.get("/api/tasks/?ordering=-created_at")
        self.assertEqual(response.data["results"][0]["title"], "Pay rent")

    def test_all_together(self):
        response = self.client.get("/api/tasks/?priority=high&completed=false&search=task&ordering=title&page=1")
        self.assertEqual(response.status_code, 200)
        titles = [t["title"] for t in response.data["results"]]
        self.assertEqual(titles, sorted(titles))
        self.assertEqual(response.data["count"], 4)  # Task 5, 7, 9, 11

    def test_priority_endpoint(self):
        self.assertEqual(self.client.get("/api/tasks/priority/high/").data["count"], 7)
        assert_error_shape(self, self.client.get("/api/tasks/priority/urgent/"), 400, "INVALID_PRIORITY")

    def test_invalid_page_uses_error_shape(self):
        assert_error_shape(self, self.client.get("/api/tasks/?page=99"), 404, "NOT_FOUND")


class ParserUnitTests(APITestCase):
    def test_examples(self):
        today = date(2026, 11, 29)
        result = ai.parse_task_text("Remind me to pay rent on the 1st of every month", today)
        self.assertEqual(result["title"], "Pay rent")
        self.assertEqual(result["due_date"], "2026-12-01")
        self.assertEqual(result["recurrence"], "monthly")
        self.assertEqual(ai.parse_task_text("Call mom tomorrow", today)["due_date"], "2026-11-30")
