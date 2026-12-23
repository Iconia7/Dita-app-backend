from rest_framework import serializers

from .models import AppConfig, AppUpdate, Exam, Resource, Task, Semester


class ExamSerializer(serializers.ModelSerializer):
    """Serializer for the Exam model, including all fields."""

    class Meta:
        model = Exam
        fields = "__all__"


class TaskSerializer(serializers.ModelSerializer):
    """
    Serializer for the Task model, including all fields.
    The user and created_at fields are set to read-only to prevent modification through the API,
    ensuring that the task is always associated with the correct user and timestamp when created.
    """

    class Meta:
        model = Task
        fields = "__all__"
        read_only_fields = ["user", "created_at"]


class ResourceSerializer(serializers.ModelSerializer):
    """Serializer for the Resource model, including all fields."""

    class Meta:
        model = Resource
        fields = ["id", "title", "resource_type", "link", "file", "description"]


class SemesterSerializer(serializers.ModelSerializer):
    """Name and dates of a semester."""

    class Meta:
        model = Semester
        fields = ["name", "starts_on", "ends_on"]


class AppConfigSerializer(serializers.ModelSerializer):
    """Serializer for the AppConfig model, including all fields."""

    class Meta:
        model = AppConfig
        fields = "__all__"


class AppUpdateSerializer(serializers.ModelSerializer):
    """Serializer for the AppUpdate model, including all fields."""

    class Meta:
        model = AppUpdate
        fields = "__all__"
