from rest_framework import serializers

from .models import Task

PRIORITY_VALUES = [choice for choice, _ in Task.Priority.choices]
RECURRENCE_VALUES = [choice for choice, _ in Task.Recurrence.choices]


class TaskSerializer(serializers.ModelSerializer):
    title = serializers.CharField(
        max_length=200,
        error_messages={
            "blank": "must not be empty",
            "required": "is required",
            "null": "must not be empty",
            "invalid": "must be a string",
            "max_length": "must be at most 200 characters",
        },
    )
    description = serializers.CharField(
        error_messages={
            "blank": "must not be empty",
            "required": "is required",
            "null": "must not be empty",
            "invalid": "must be a string",
        },
    )
    completed = serializers.BooleanField(required=False)
    due_date = serializers.DateField(
        required=False,
        allow_null=True,
        format="%Y-%m-%d",
        input_formats=["%Y-%m-%d"],
        error_messages={
            "invalid": "must be a real date in YYYY-MM-DD format",
            "datetime": "must be a date (YYYY-MM-DD), not a datetime",
        },
    )
    priority = serializers.ChoiceField(
        choices=PRIORITY_VALUES,
        required=False,
        error_messages={"invalid_choice": "must be one of low, medium, high"},
    )
    recurrence = serializers.ChoiceField(
        choices=RECURRENCE_VALUES,
        required=False,
        allow_null=True,
        error_messages={"invalid_choice": "must be one of daily, weekly, monthly, yearly"},
    )
    subtask_count = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "id",
            "title",
            "description",
            "completed",
            "due_date",
            "priority",
            "recurrence",
            "parent",
            "subtask_count",
            "created_at",
            "updated_at",
        ]
        # Subtasks are created only through /api/tasks/{id}/subtasks/ or
        # /breakdown/, so the parent can't be set or changed directly.
        read_only_fields = ["id", "parent", "created_at", "updated_at"]

    def get_subtask_count(self, obj):
        return obj.subtasks.count()

    def to_internal_value(self, data):
        """Add a strict boolean check for `completed`.

        DRF's BooleanField happily accepts "yes", "1", "true" (strings).
        The brief says completed must be a boolean, so only real JSON
        true/false are allowed.
        """
        extra_errors = {}
        if hasattr(data, "get") and "completed" in data:
            if not isinstance(data.get("completed"), bool):
                extra_errors["completed"] = ["must be a boolean (true or false)"]

        try:
            value = super().to_internal_value(data)
        except serializers.ValidationError as exc:
            errors = dict(exc.detail) if isinstance(exc.detail, dict) else {"non_field_errors": exc.detail}
            errors.update(extra_errors)
            raise serializers.ValidationError(errors)

        if extra_errors:
            raise serializers.ValidationError(extra_errors)
        return value
