from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from .client_ip import client_ip
from .serializers import CreateContactMSG
from .spam import looks_like_spam
from .throttling import ContactThrottle


class CreateMessage(GenericAPIView):
    """
    View used to create a message by an anonymous user
    """

    serializer_class = CreateContactMSG
    throttle_classes = [ContactThrottle]
    throttle_scope = "contact-message"

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # The answer is the same either way: a sender is not told they were
        # taken for spam.
        serializer.save(
            ip_address=client_ip(request),
            is_spam=looks_like_spam(**serializer.validated_data),
        )
        data = {
            "success": True,
            "response": "Message created"
        }

        return Response(data, status=status.HTTP_201_CREATED)
