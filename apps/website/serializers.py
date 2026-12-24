from rest_framework import serializers

from .models import ContactMessage, Leader


class LeaderSerializer(serializers.ModelSerializer):
    class Meta:
        model = Leader
        fields = ["id", "group", "name", "role", "bio", "photo", "linkedin_url", "github_url"]


class ContactMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactMessage
        fields = ["name", "email", "phone", "topic", "message"]
        # TextField's max_length only limits the admin's text box, so it is repeated here
        extra_kwargs = {"message": {"max_length": 4000}}
