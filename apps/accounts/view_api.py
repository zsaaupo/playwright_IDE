from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsVerifiedAccount

from .serializers import AccountActionSerializer, AccountSerializer, ProfileSerializer
from .services.accounts import logout_account, update_profile


@method_decorator([never_cache, csrf_protect], name="dispatch")
class AccountActionAPI(APIView):
    flow = None

    @property
    def throttle_scope(self):
        return self.flow.throttle_scope

    def get_permissions(self):
        return [IsVerifiedAccount() if self.flow.protected else AllowAny()]

    def post(self, request):
        serializer = AccountActionSerializer(data=request.data, context={"form_class": self.flow.form})
        serializer.is_valid(raise_exception=True)
        try:
            result = self.flow.submit(request, **serializer.validated_data)
        except DjangoValidationError as error:
            raise ValidationError(getattr(error, "message_dict", {"non_field_errors": error.messages})) from error

        data = {"user": AccountSerializer(result).data} if result else {"message": self.flow.message}
        return Response(data, status=self.flow.status)


@method_decorator([never_cache, csrf_protect], name="dispatch")
class LogoutAPI(APIView):
    permission_classes = [IsVerifiedAccount]

    def post(self, request):
        logout_account(request)
        return Response(status=204)


@method_decorator(never_cache, name="dispatch")
class CurrentUserAPI(APIView):
    permission_classes = [IsVerifiedAccount]

    def get(self, request):
        return Response(AccountSerializer(request.user).data)


@method_decorator([never_cache, csrf_protect], name="dispatch")
class ProfileAPI(APIView):
    permission_classes = [IsVerifiedAccount]

    def patch(self, request):
        serializer = ProfileSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = update_profile(request.user, **serializer.validated_data)
        return Response(AccountSerializer(user).data)
