from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from .client_ip import client_ip
from .serializers import CreateContactMSG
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
        serializer.save(ip_address=client_ip(request))
        data = {
            "success": True,
            "response": "Message created"
        }

        return Response(data, status=status.HTTP_201_CREATED)
