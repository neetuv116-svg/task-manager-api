from django.db import transaction
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from . import ai
from .errors import error_response, serializer_errors_to_details
from .idempotency import idempotent
from .models import Task
from .serializers import PRIORITY_VALUES, TaskSerializer


def validation_error(serializer_errors, status_code=status.HTTP_400_BAD_REQUEST,
                     code="VALIDATION_ERROR", message="Validation failed", prefix=""):
    return error_response(code, message, serializer_errors_to_details(serializer_errors, prefix), status_code)


def not_found(pk):
    return error_response(
        "NOT_FOUND",
        "Task not found",
        [{"field": "id", "issue": f"no task with id {pk}"}],
        status.HTTP_404_NOT_FOUND,
    )


def nesting_error(task):
    return error_response(
        "SUBTASK_NESTING_NOT_ALLOWED",
        "A subtask cannot have its own subtasks",
        [{"field": "id", "issue": f"task {task.pk} is already a subtask of task {task.parent_id}"}],
        status.HTTP_400_BAD_REQUEST,
    )


def today():
    """Today's date in the project time zone (settings.TIME_ZONE)."""
    return timezone.localdate()


class TaskViewSet(viewsets.ModelViewSet):
    """
    /api/tasks/                    GET list, POST create
    /api/tasks/{id}/               GET, PUT, PATCH, DELETE
    /api/tasks/from-text/          POST natural-language create
    /api/tasks/{id}/subtasks/      GET list, POST create subtask
    /api/tasks/{id}/breakdown/     POST auto-split into subtasks
    /api/tasks/priority/{level}/   GET tasks with that priority
    """

    queryset = Task.objects.all()
    serializer_class = TaskSerializer
    filterset_fields = ["completed", "priority", "parent"]
    search_fields = ["title", "description"]
    ordering_fields = ["created_at", "updated_at", "due_date", "title", "id"]
    ordering = ["-created_at", "-id"]

    # ---- helpers ---------------------------------------------------------
    def _get_task(self, pk):
        try:
            return Task.objects.get(pk=pk)
        except (Task.DoesNotExist, ValueError, TypeError):
            return None

    def _paginated(self, queryset):
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(queryset, many=True).data)

    # ---- CRUD overrides (validation + 404 in our error shape) ------------
    @idempotent
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            return validation_error(serializer.errors)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def retrieve(self, request, pk=None, *args, **kwargs):
        task = self._get_task(pk)
        if task is None:
            return not_found(pk)
        return Response(self.get_serializer(task).data)

    def update(self, request, pk=None, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        task = self._get_task(pk)
        if task is None:
            return not_found(pk)
        serializer = self.get_serializer(task, data=request.data, partial=partial)
        if not serializer.is_valid():
            return validation_error(serializer.errors)
        serializer.save()
        return Response(serializer.data)

    def destroy(self, request, pk=None, *args, **kwargs):
        task = self._get_task(pk)
        if task is None:
            return not_found(pk)
        task.delete()  # on_delete=CASCADE removes its subtasks too
        return Response(status=status.HTTP_204_NO_CONTENT)

    # ---- Step 4: natural-language creation --------------------------------
    @action(detail=False, methods=["post"], url_path="from-text")
    @idempotent
    def from_text(self, request):
        text = request.data.get("text") if hasattr(request.data, "get") else None
        if not isinstance(text, str) or not text.strip():
            return error_response(
                "VALIDATION_ERROR",
                "Validation failed",
                [{"field": "text", "issue": "must be a non-empty string"}],
            )

        try:
            parse = ai.get_text_parser()
        except ai.ParserUnavailable as exc:
            return error_response(
                "LLM_UNAVAILABLE",
                "The language model is not configured",
                [{"field": "LLM_API_KEY", "issue": str(exc)}],
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            parsed = parse(text, today())
        except Exception as exc:  # parser crashed -> upstream failure
            return error_response(
                "PARSER_FAILED",
                "Could not parse the task text",
                [{"field": "text", "issue": str(exc) or exc.__class__.__name__}],
                status.HTTP_502_BAD_GATEWAY,
            )

        if not isinstance(parsed, dict):
            return error_response(
                "PARSER_OUTPUT_INVALID",
                "Parser returned an invalid result",
                [{"field": "parser", "issue": "must return a dictionary"}],
                status.HTTP_502_BAD_GATEWAY,
            )

        # Never trust the output: validate exactly like user input.
        serializer = self.get_serializer(data=parsed)
        if not serializer.is_valid():
            return validation_error(
                serializer.errors,
                status.HTTP_502_BAD_GATEWAY,
                code="PARSER_OUTPUT_INVALID",
                message="Parser returned an invalid task; nothing was saved",
            )
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    # ---- Step 5: subtasks -------------------------------------------------
    @action(detail=True, methods=["get", "post"])
    def subtasks(self, request, pk=None):
        task = self._get_task(pk)
        if task is None:
            return not_found(pk)

        if request.method == "GET":
            return self._paginated(task.subtasks.all())

        if task.is_subtask:
            return nesting_error(task)
        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            return validation_error(serializer.errors)
        serializer.save(parent=task)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    @idempotent
    def breakdown(self, request, pk=None):
        task = self._get_task(pk)
        if task is None:
            return not_found(pk)
        if task.is_subtask:
            return nesting_error(task)

        try:
            items = ai.break_down_task(task)
        except Exception as exc:
            return error_response(
                "BREAKDOWN_FAILED",
                "Could not break the task down",
                [{"field": "task", "issue": str(exc) or exc.__class__.__name__}],
                status.HTTP_502_BAD_GATEWAY,
            )

        if not isinstance(items, list) or not items:
            return error_response(
                "BREAKDOWN_OUTPUT_INVALID",
                "Breakdown returned an invalid result",
                [{"field": "subtasks", "issue": "must be a non-empty list"}],
                status.HTTP_502_BAD_GATEWAY,
            )

        # Validate EVERY item first; if any is invalid, save none.
        serializers = [self.get_serializer(data=item) for item in items]
        details = []
        for index, serializer in enumerate(serializers):
            if not serializer.is_valid():
                details.extend(serializer_errors_to_details(serializer.errors, f"subtasks[{index}]"))
        if details:
            return error_response(
                "BREAKDOWN_OUTPUT_INVALID",
                "Breakdown returned invalid subtasks; nothing was saved",
                details,
                status.HTTP_502_BAD_GATEWAY,
            )

        with transaction.atomic():
            created = [serializer.save(parent=task) for serializer in serializers]

        return Response(
            {
                "parent": self.get_serializer(task).data,
                "subtasks": self.get_serializer(created, many=True).data,
            },
            status=status.HTTP_201_CREATED,
        )

    # ---- Step 7: priority endpoint ---------------------------------------
    @action(detail=False, methods=["get"], url_path=r"priority/(?P<level>[^/.]+)")
    def priority(self, request, level=None):
        level = (level or "").lower()
        if level not in PRIORITY_VALUES:
            return error_response(
                "INVALID_PRIORITY",
                "Invalid priority level",
                [{"field": "level", "issue": "must be one of low, medium, high"}],
            )
        queryset = self.filter_queryset(self.get_queryset()).filter(priority=level)
        return self._paginated(queryset)
