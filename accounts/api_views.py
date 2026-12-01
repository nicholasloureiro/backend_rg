"""
Views API para o app accounts
"""

import re

from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.core.paginator import Paginator, EmptyPage
from django.shortcuts import get_object_or_404
from django.db import models, transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from .models import City, Person, PersonsAdresses, PersonsContacts, PersonType
from .client_identity import cpf_owner, cpf_taken_response, is_client
from .utils import format_cpf, is_placeholder_cpf, normalize_cpf, validate_cpf
from .serializers import (
    ClientListSerializer,
    ClientRegisterSerializer,
    ClientSearchSerializer,
    ClientSerializer,
    ClientUpdateSerializer,
    EmployeeRegisterSerializer,
    EmployeeToggleStatusSerializer,
    EmployeeUpdateSerializer,
    PasswordResetSerializer,
    PersonSerializer,
)


@extend_schema(
    tags=["auth"],
    summary="Login de usuário",
    description="Autentica um usuário e retorna access token e refresh token",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "username": {"type": "string", "description": "CPF do usuário"},
                "password": {"type": "string", "description": "Senha do usuário"},
            },
            "required": ["username", "password"],
        }
    },
    responses={
        200: {
            "description": "Login realizado com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "access": {"type": "string", "description": "Access token JWT"},
                "refresh": {"type": "string", "description": "Refresh token JWT"},
                "user": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "username": {"type": "string"},
                        "is_active": {"type": "boolean"},
                        "person_type": {"type": "string"},
                    },
                },
            },
        },
        400: {"description": "Dados inválidos"},
        401: {"description": "Credenciais inválidas"},
    },
    examples=[
        OpenApiExample(
            "Login bem-sucedido",
            value={
                "success": True,
                "access": "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9...",
                "refresh": "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9...",
                "user": {
                    "id": 1,
                    "username": "12345678901",
                    "is_active": True,
                    "person_type": "ATENDENTE",
                },
            },
            response_only=True,
            status_codes=["200"],
        )
    ],
)
class LoginAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        """Login de usuário via API com JWT"""
        username = request.data.get("username")
        password = request.data.get("password")

        if not username or not password:
            return Response(
                {"error": "Username e password são obrigatórios"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # O login é o CPF; aceita com máscara ou como número.
        username = normalize_cpf(username)

        user = authenticate(request, username=username, password=password)

        if user:
            # Gerar tokens JWT
            refresh = RefreshToken.for_user(user)

            # Buscar informações da pessoa
            person_type = "N/A"
            try:
                person = user.person
                person_type = person.person_type.type if person.person_type else "N/A"
            except Exception as e:
                return Response(
                    {"error": f"Erro ao buscar informações da pessoa: {str(e)}"},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

            return Response(
                {
                    "success": True,
                    "access": str(refresh.access_token),
                    "refresh": str(refresh),
                    "user": {
                        "id": user.id,
                        "username": user.username,
                        "is_active": user.is_active,
                        "person_type": person_type,
                    },
                }
            )
        else:
            return Response(
                {"error": "CPF ou senha incorretos"},
                status=status.HTTP_401_UNAUTHORIZED,
            )


@extend_schema(
    tags=["auth"],
    summary="Refresh token",
    description="Renova o access token usando o refresh token",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "refresh": {"type": "string", "description": "Refresh token JWT"},
            },
            "required": ["refresh"],
        }
    },
    responses={
        200: {
            "description": "Token renovado com sucesso",
            "type": "object",
            "properties": {
                "access": {"type": "string", "description": "Novo access token JWT"},
            },
        },
        401: {"description": "Refresh token inválido ou expirado"},
    },
)
class RefreshTokenAPIView(TokenRefreshView):
    """Endpoint para renovar access token"""

    pass


@extend_schema(
    tags=["auth"],
    summary="Logout",
    description="Invalida o refresh token atual",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "refresh": {
                    "type": "string",
                    "description": "Refresh token JWT para invalidar",
                },
            },
            "required": ["refresh"],
        }
    },
    responses={
        200: {
            "description": "Logout realizado com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
            },
        },
        400: {"description": "Refresh token inválido"},
    },
)
class LogoutAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        """Logout de usuário via API"""
        try:
            refresh_token = request.data.get("refresh")
            if not refresh_token:
                return Response(
                    {"error": "Refresh token é obrigatório"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            token = RefreshToken(refresh_token)
            token.blacklist()

            return Response(
                {
                    "success": True,
                    "message": "Logout realizado com sucesso",
                }
            )
        except Exception as e:
            return Response(
                {"error": f"Token inválido - {str(e)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )


@extend_schema(
    tags=["auth"],
    summary="Registro de usuário",
    description="Cria uma nova conta de usuário",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "username": {"type": "string", "description": "Nome de usuário"},
                "password": {"type": "string", "description": "Senha"},
                "password_confirm": {
                    "type": "string",
                    "description": "Confirmação da senha",
                },
                "name": {"type": "string", "description": "Nome completo"},
                "cpf": {"type": "string", "description": "CPF"},
                "email": {"type": "string", "format": "email", "description": "Email"},
                "phone": {"type": "string", "description": "Telefone"},
            },
            "required": [
                "username",
                "password",
                "password_confirm",
                "name",
                "cpf",
                "email",
                "phone",
            ],
        }
    },
    responses={
        200: {
            "description": "Usuário criado com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "access": {"type": "string", "description": "Access token JWT"},
                "refresh": {"type": "string", "description": "Refresh token JWT"},
                "user": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "username": {"type": "string"},
                        "name": {"type": "string"},
                    },
                },
            },
        },
        400: {"description": "Dados inválidos ou usuário já existe"},
    },
)
class RegisterAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        """Registro de novo usuário via API"""
        username = request.data.get("username")
        password = request.data.get("password")
        password_confirm = request.data.get("password_confirm")
        name = request.data.get("name")
        cpf = normalize_cpf(request.data.get("cpf"))
        email = (request.data.get("email") or "").strip()
        phone = request.data.get("phone")

        # Tratar email vazio como None
        if not email:
            email = None

        errors = {}

        if password != password_confirm:
            errors["password_error"] = "As senhas não coincidem."
        if User.objects.filter(username=username).exists():
            errors["username_error"] = "Nome de usuário já está em uso."
        # Normaliza antes de procurar: "529.982.247-25" e "52998224725" são o mesmo CPF.
        if not validate_cpf(cpf):
            errors["cpf_error"] = "CPF inválido."
        elif Person.objects.filter(cpf=cpf).exists():
            errors["cpf_error"] = "CPF já cadastrado."

        if errors:
            return Response({"errors": errors}, status=status.HTTP_400_BAD_REQUEST)

        try:
            user = User.objects.create_user(username=username, password=password)
            employee_type, _ = PersonType.objects.get_or_create(type="ATENDENTE")
            person = Person.objects.create(
                user=user, name=name, cpf=cpf, person_type=employee_type
            )
            # Criar contato (emails e telefones podem ser compartilhados)
            PersonsContacts.objects.create(email=email, phone=phone, person=person)

            # Gerar tokens JWT
            refresh = RefreshToken.for_user(user)

            return Response(
                {
                    "success": True,
                    "access": str(refresh.access_token),
                    "refresh": str(refresh),
                    "user": {"id": user.id, "username": user.username, "name": name},
                }
            )
        except Exception as e:
            return Response(
                {"error": f"Erro ao criar usuário: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["accounts"],
    summary="Busca de cidades",
    description="Busca cidades por nome",
    parameters=[
        OpenApiParameter(
            name="q",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Termo de busca para o nome da cidade",
            examples=[OpenApiExample("Exemplo", value="São Paulo")],
        )
    ],
    responses={
        200: {
            "description": "Lista de cidades encontradas",
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "name": {"type": "string"}},
            },
        }
    },
)
class CitySearchAPIView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        """Busca de cidades por nome"""
        query = request.GET.get("q", "")
        if not query:
            return Response([], status=status.HTTP_200_OK)

        cities = City.objects.filter(name__icontains=query).values("id", "name")[:10]
        return Response(list(cities))


@extend_schema(
    tags=["accounts"],
    summary="Registro de funcionário",
    description="Cria um novo funcionário no sistema",
    request=EmployeeRegisterSerializer,
    responses={
        200: {
            "description": "Funcionário criado com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "password": {
                    "type": "string",
                    "description": "Senha gerada automaticamente",
                },
                "employee": {"$ref": "#/components/schemas/Person"},
            },
        },
        400: {"description": "Dados inválidos ou funcionário já existe"},
    },
)
class EmployeeRegisterAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        """Registro de funcionário via API"""
        user_person = getattr(request.user, "person", None)
        if not user_person or user_person.person_type.type != "ADMINISTRADOR":
            return Response(
                {"error": "Apenas administradores podem registrar novos funcionários."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = EmployeeRegisterSerializer(data=request.data)

        if serializer.is_valid():
            try:
                result = serializer.save()
                return Response(
                    {
                        "success": True,
                        "password": result["password"],
                        "employee": PersonSerializer(result["person"]).data,
                    }
                )
            except Exception as e:
                return Response(
                    {"error": f"Erro ao criar funcionário: {str(e)}"},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@extend_schema(
    tags=["accounts"],
    summary="Lista de funcionários",
    description="Retorna a lista de todos os funcionários",
    responses={
        200: {
            "description": "Lista de funcionários",
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "cpf": {"type": "string"},
                    "email": {"type": "string"},
                    "phone": {"type": "string"},
                    "role": {"type": "string"},
                    "active": {"type": "boolean"},
                },
            },
        }
    },
)
class EmployeeListAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Lista de funcionários"""
        employees = Person.objects.filter(
            person_type__type__in=["ATENDENTE", "RECEPÇÃO", "ADMINISTRADOR"]
        ).select_related("user", "person_type")

        data = []
        for emp in employees:
            # Buscar contato mais recente baseado em date_created
            contact = emp.contacts.order_by("-date_created", "-id").first()
            data.append(
                {
                    "id": emp.id,
                    "name": emp.name,
                    "cpf": emp.cpf,
                    "email": contact.email if contact else "",
                    "phone": contact.phone if contact else "",
                    "role": emp.person_type.type,
                    "active": emp.user.is_active if emp.user else False,
                }
            )

        return Response(data)


class EmployeeToggleStatusAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = EmployeeToggleStatusSerializer

    def post(self, request):
        """Ativa/desativa funcionário"""
        try:
            person_id = request.data.get("person_id")
            new_status = str(request.data.get("active")).lower() in ["true", "1", "on"]

            person = Person.objects.get(id=person_id)
            if person.user:
                person.user.is_active = new_status
                person.user.save()

                return Response({"success": True, "active": new_status})
            else:
                return Response(
                    {"error": "Funcionário não possui usuário associado"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except Person.DoesNotExist:
            return Response(
                {"error": "Funcionário não encontrado"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception as e:
            return Response(
                {"error": f"Erro ao alterar status: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["accounts"],
    summary="Atualizar dados de funcionário",
    description="Atualiza os dados de um funcionário existente. Administradores podem atualizar qualquer funcionário, incluindo o cargo. Funcionários podem atualizar apenas seus próprios dados (exceto cargo).",
    request=EmployeeUpdateSerializer,
    responses={
        200: {
            "description": "Dados atualizados com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "employee": {"$ref": "#/components/schemas/Person"},
            },
        },
        400: {"description": "Dados inválidos"},
        403: {"description": "Permissão negada"},
        404: {"description": "Funcionário não encontrado"},
        500: {"description": "Erro interno do servidor"},
    },
)
class EmployeeUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = EmployeeUpdateSerializer

    def put(self, request, person_id):
        """Atualizar dados de funcionário"""
        try:
            # Verificar se o usuário é ADMINISTRADOR ou está atualizando seus próprios dados
            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            is_self_update = user_person and user_person.id == person_id

            if not (is_admin or is_self_update):
                return Response(
                    {
                        "error": "Apenas administradores podem atualizar outros funcionários ou você pode atualizar seus próprios dados."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Buscar o funcionário
            try:
                person = Person.objects.get(id=person_id)
                if person.person_type.type not in [
                    "ADMINISTRADOR",
                    "ATENDENTE",
                    "RECEPÇÃO",
                ]:
                    return Response(
                        {"error": "Pessoa não é um funcionário."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            except Person.DoesNotExist:
                return Response(
                    {"error": "Funcionário não encontrado."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            # Se não for admin, ignorar alteração de cargo silenciosamente
            # (será tratado após validação do serializer)

            # Validar dados
            serializer = self.serializer_class(
                data=request.data, context={"person_id": person_id}
            )
            if not serializer.is_valid():
                return Response(
                    {"error": "Dados inválidos", "details": serializer.errors},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Atualizar dados da pessoa
            if serializer.validated_data.get("name"):
                person.name = serializer.validated_data["name"].upper()

            if serializer.validated_data.get("role") and is_admin:
                new_role = serializer.validated_data["role"]
                person_type, _ = PersonType.objects.get_or_create(type=new_role)
                person.person_type = person_type

            person.updated_by = request.user
            person.save()

            # Atualizar contatos
            # Buscar contato mais recente baseado em date_created
            contact = person.contacts.order_by("-date_created", "-id").first()
            if contact:
                if serializer.validated_data.get("email"):
                    contact.email = serializer.validated_data["email"]
                if serializer.validated_data.get("phone"):
                    contact.phone = serializer.validated_data["phone"]
                contact.updated_by = request.user
                contact.save()
            else:
                # Criar contato se não existir (permitindo emails e telefones compartilhados)
                email = serializer.validated_data.get("email", "")
                phone = serializer.validated_data.get("phone", "")

                PersonsContacts.objects.create(
                    person=person,
                    email=email,
                    phone=phone,
                    created_by=request.user,
                )

            message = (
                "Dados atualizados com sucesso"
                if is_self_update
                else "Funcionário atualizado com sucesso"
            )

            return Response(
                {
                    "success": True,
                    "message": message,
                    "employee": PersonSerializer(person).data,
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao atualizar dados: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["auth"],
    summary="Atualizar dados do usuário logado",
    description="Permite que o usuário atualize seus próprios dados (nome, email, telefone). Não permite alteração de cargo.",
    request=EmployeeUpdateSerializer,
    responses={
        200: {
            "description": "Dados atualizados com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "user": {"$ref": "#/components/schemas/Person"},
            },
        },
        400: {"description": "Dados inválidos"},
        401: {"description": "Usuário não autenticado"},
        500: {"description": "Erro interno do servidor"},
    },
)
class UserSelfUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = EmployeeUpdateSerializer

    def put(self, request):
        """Atualizar dados do usuário logado"""
        try:
            user_person = getattr(request.user, "person", None)
            if not user_person:
                return Response(
                    {"error": "Usuário não possui dados de pessoa associados."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Verificar se é funcionário
            if user_person.person_type.type not in [
                "ADMINISTRADOR",
                "ATENDENTE",
                "RECEPÇÃO",
            ]:
                return Response(
                    {"error": "Apenas funcionários podem atualizar dados."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Remover role dos dados se presente (usuário não pode alterar seu próprio cargo)
            data = request.data.copy()
            if "role" in data:
                del data["role"]

            # Validar dados
            serializer = self.serializer_class(
                data=data, context={"person_id": user_person.id}
            )
            if not serializer.is_valid():
                return Response(
                    {"error": "Dados inválidos", "details": serializer.errors},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Atualizar dados da pessoa
            if serializer.validated_data.get("name"):
                user_person.name = serializer.validated_data["name"].upper()

            user_person.updated_by = request.user
            user_person.save()

            # Atualizar contatos
            # Buscar contato mais recente baseado em date_created
            contact = user_person.contacts.order_by("-date_created", "-id").first()
            if contact:
                if serializer.validated_data.get("email"):
                    contact.email = serializer.validated_data["email"]
                if serializer.validated_data.get("phone"):
                    contact.phone = serializer.validated_data["phone"]
                contact.updated_by = request.user
                contact.save()
            else:
                # Criar contato se não existir (emails e telefones podem ser compartilhados)
                email = serializer.validated_data.get("email", "")
                phone = serializer.validated_data.get("phone", "")

                PersonsContacts.objects.create(
                    person=user_person,
                    email=email,
                    phone=phone,
                    created_by=request.user,
                )

            return Response(
                {
                    "success": True,
                    "message": "Seus dados foram atualizados com sucesso",
                    "user": PersonSerializer(user_person).data,
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao atualizar dados: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["accounts"],
    summary="Registro/Atualização de cliente",
    description="Cria um novo cliente ou atualiza um cliente existente baseado no CPF. Se o CPF já existir, atualiza os dados do cliente e cria novos registros de contato e endereço.",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "nome": {"type": "string", "description": "Nome completo do cliente"},
                "cpf": {"type": "string", "description": "CPF do cliente"},
                "email": {
                    "type": "string",
                    "format": "email",
                    "description": "Email do cliente (opcional)",
                },
                "telefone": {"type": "string", "description": "Telefone do cliente (opcional)"},
                "cep": {"type": "string", "description": "CEP do endereço (opcional)"},
                "rua": {"type": "string", "description": "Rua do endereço (opcional)"},
                "numero": {
                    "type": "string",
                    "description": "Número do endereço (opcional)",
                },
                "bairro": {
                    "type": "string",
                    "description": "Bairro do endereço (opcional)",
                },
                "cidade": {
                    "type": "string",
                    "description": "Nome da cidade (opcional)",
                },
            },
            "required": ["nome", "cpf"],
        }
    },
    responses={
        200: {
            "description": "Cliente criado/atualizado com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "client": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "cpf": {"type": "string"},
                        "email": {"type": "string"},
                        "phone": {"type": "string"},
                        "address": {
                            "type": "object",
                            "properties": {
                                "street": {"type": "string"},
                                "number": {"type": "string"},
                                "neighborhood": {"type": "string"},
                                "city": {"type": "string"},
                                "cep": {"type": "string"},
                                "complemento": {"type": "string"},
                            },
                        },
                    },
                },
            },
        },
        400: {"description": "Dados inválidos"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ClientRegisterAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ClientRegisterSerializer

    def post(self, request):
        """Registro/Atualização de cliente via API"""
        try:
            # Validar dados
            serializer = self.serializer_class(data=request.data)
            if not serializer.is_valid():
                return Response(
                    {"error": "Dados inválidos", "details": serializer.errors},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            validated_data = serializer.validated_data
            nome = validated_data.get("nome")
            cpf = normalize_cpf(validated_data.get("cpf"))
            email = validated_data.get("email", "")
            telefone = validated_data.get("telefone")

            # Validar CPF
            if not validate_cpf(cpf):
                return Response(
                    {"error": "CPF inválido. Verifique os dígitos."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Cadastrar nunca atualiza: um CPF que já existe é de outra pessoa
            # (ou do mesmo cliente, que se edita pelo id). Antes, este caminho
            # renomeava o dono do CPF, fosse cliente, colega ou administrador.
            owner = cpf_owner(cpf)
            if owner:
                return cpf_taken_response(owner)

            client_type, _ = PersonType.objects.get_or_create(type="CLIENTE")
            person = Person.objects.create(
                cpf=cpf,
                name=nome.upper(),
                person_type=client_type,
                created_by=request.user,
            )
            created = True

            # Criar novo contato (emails e telefones podem ser compartilhados)
            if email or telefone:
                # Sempre criar novo contato para garantir que os dados mais recentes sejam considerados
                PersonsContacts.objects.create(
                    email=email,
                    phone=telefone,
                    person=person,
                    created_by=request.user,
                )

            # Criar novo endereço se dados fornecidos
            address_data = {
                "cep": validated_data.get("cep", ""),
                "street": validated_data.get("rua", ""),
                "number": validated_data.get("numero", ""),
                "neighborhood": validated_data.get("bairro", ""),
                "city_name": validated_data.get("cidade", ""),
                "complemento": validated_data.get("complemento", ""),
            }

            # Verificar se há dados de endereço para salvar
            has_address_data = any(
                address_data[key]
                for key in [
                    "cep",
                    "street",
                    "number",
                    "neighborhood",
                    "city_name",
                    "complemento",
                ]
            )

            if has_address_data:
                # Buscar ou criar cidade
                city_obj = None
                if address_data["city_name"]:
                    city_obj, _ = City.objects.get_or_create(
                        name=address_data["city_name"].upper(),
                        defaults={"uf": "SP", "code": "0000"},  # Valores padrão
                    )

                # Criar endereço
                PersonsAdresses.objects.create(
                    person=person,
                    street=address_data["street"],
                    number=address_data["number"],
                    cep=address_data["cep"],
                    neighborhood=address_data["neighborhood"],
                    complemento=address_data["complemento"],
                    city=city_obj,
                    created_by=request.user,
                )

            # Buscar dados mais recentes para retorno
            contact = (
                person.contacts.filter(date_created__isnull=False)
                .order_by("-date_created", "-id")
                .first()
            )
            if not contact:
                # Se não houver contato com date_created, buscar o mais recente por ID
                contact = person.contacts.order_by("-id").first()

            address = (
                person.personsadresses_set.filter(date_created__isnull=False)
                .order_by("-date_created", "-id")
                .first()
            )
            if not address:
                # Se não houver endereço com date_created, buscar o mais recente por ID
                address = person.personsadresses_set.order_by("-id").first()

            response_data = {
                "id": person.id,
                "name": person.name,
                "cpf": person.cpf,
                "email": contact.email if contact else "",
                "phone": contact.phone if contact else "",
                "address": (
                    {
                        "street": address.street if address else "",
                        "number": address.number if address else "",
                        "neighborhood": address.neighborhood if address else "",
                        "city": address.city.name if address and address.city else "",
                        "cep": address.cep if address else "",
                        "complemento": address.complemento if address else "",
                    }
                    if address
                    else None
                ),
            }

            message = (
                "Cliente criado com sucesso"
                if created
                else "Cliente atualizado com sucesso"
            )

            return Response(
                {"success": True, "message": message, "client": response_data}
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao processar cliente: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ClientSearchAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ClientSearchSerializer

    def get(self, request):
        """Busca cliente por CPF"""
        cpf_raw = request.GET.get("cpf", "")

        if not cpf_raw.strip():
            return Response(
                {"error": "CPF é obrigatório"}, status=status.HTTP_400_BAD_REQUEST
            )

        # Cliente infantil é localizado pelo identificador, que não é só dígitos.
        if is_placeholder_cpf(cpf_raw):
            cpf = cpf_raw.strip().upper()
        else:
            cpf = normalize_cpf(cpf_raw)

        try:
            if not cpf:
                raise Person.DoesNotExist
            person = Person.objects.get(cpf=cpf)

            # Buscar contato mais recente baseado em date_created
            contact = (
                person.contacts.filter(date_created__isnull=False)
                .order_by("-date_created", "-id")
                .first()
            )
            if not contact:
                # Se não houver contato com date_created, buscar o mais recente por ID
                contact = person.contacts.order_by("-id").first()

            # Buscar endereço mais recente baseado em date_created
            address = (
                person.personsadresses_set.filter(date_created__isnull=False)
                .order_by("-date_created", "-id")
                .first()
            )
            if not address:
                # Se não houver endereço com date_created, buscar o mais recente por ID
                address = person.personsadresses_set.order_by("-id").first()

            data = {
                "id": person.id,
                "name": person.name,
                "cpf": person.cpf,
                "email": contact.email if contact else "",
                "phone": contact.phone if contact else "",
                "address": (
                    {
                        "street": address.street if address else "",
                        "number": address.number if address else "",
                        "neighborhood": address.neighborhood if address else "",
                        "city": address.city.name if address else "",
                        "cep": address.cep if address else "",
                        "complemento": address.complemento if address else "",
                    }
                    if address
                    else None
                ),
            }

            return Response(data)

        except Person.DoesNotExist:
            return Response(
                {"error": "Cliente não encontrado"}, status=status.HTTP_404_NOT_FOUND
            )


MAX_CLIENT_PAGE_SIZE = 200
# Busca que só tem dígitos e pontuação de CPF (ponto, hífen, barra, espaço).
CPF_LIKE_SEARCH = re.compile(r"[\d.\-/\s]*\d[\d.\-/\s]*")


def _latest_dated_or_highest_id(records):
    """Registro mais recente com date_created; sem nenhum datado, o de maior id."""
    records = list(records)
    dated = [record for record in records if record.date_created is not None]
    if dated:
        return max(dated, key=lambda record: (record.date_created, record.id))
    return max(records, key=lambda record: record.id, default=None)


def _client_summary(client):
    """Dados do cliente nas respostas de listagem e detalhe."""
    contact = _latest_dated_or_highest_id(client.contacts.all())
    address = _latest_dated_or_highest_id(client.personsadresses_set.all())
    # cpf segue com o valor gravado (o identificador de criança inclusive);
    # has_cpf/cpf_formatted dizem ao formulário se há CPF de verdade, para ele
    # não tirar dígitos de "CRIANCA-…".
    has_cpf = validate_cpf(client.cpf)
    return {
        "id": client.id,
        "name": client.name,
        "cpf": client.cpf,
        "has_cpf": has_cpf,
        "cpf_formatted": format_cpf(client.cpf) if has_cpf else "",
        "is_infant": bool(client.is_infant),
        "email": contact.email if contact else "",
        "phone": contact.phone if contact else "",
        "address": (
            {
                "street": address.street,
                "number": address.number,
                "neighborhood": address.neighborhood,
                "city": address.city.name,
                "cep": address.cep,
                "complemento": address.complemento,
            }
            if address
            else None
        ),
    }


@extend_schema(
    tags=["accounts"],
    summary="Lista de clientes",
    description="Retorna a lista de todos os clientes com seus dados mais recentes",
    parameters=[
        OpenApiParameter(
            name="page",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            description="Número da página (1-based)",
            required=False,
        ),
        OpenApiParameter(
            name="page_size",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            description="Número de itens por página",
            required=False,
        ),
        OpenApiParameter(
            name="search",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description=(
                "Pesquisa livre (ILIKE) em nome, CPF, email ou telefone. CPF com máscara "
                "(inteiro ou parte) também acha: a busca compara só os dígitos."
            ),
            required=False,
        ),
    ],
    responses={200: ClientListSerializer},
)
class ClientDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, person_id):
        client = get_object_or_404(
            Person.objects.prefetch_related("contacts", "personsadresses_set__city"),
            id=person_id,
            person_type__type="CLIENTE",
        )
        return Response(_client_summary(client))


class ClientListAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Lista de clientes"""
        try:
            # Paginação
            try:
                page = int(request.GET.get("page", 1))
            except ValueError:
                page = 1
            if page <= 0:
                page = 1

            try:
                page_size = int(request.GET.get("page_size", 50))
            except ValueError:
                page_size = 50
            if page_size <= 0:
                page_size = 50

            # Buscar todos os clientes
            page_size = min(page_size, MAX_CLIENT_PAGE_SIZE)

            clients = (
                Person.objects.filter(person_type__type="CLIENTE")
                .select_related("person_type")
                .prefetch_related("contacts", "personsadresses_set__city")
            )

            # Pesquisa livre
            search = request.GET.get("search")
            if search:
                search = search.strip()
                query = (
                    models.Q(name__icontains=search)
                    | models.Q(cpf__icontains=search)
                    | models.Q(contacts__email__icontains=search)
                    | models.Q(contacts__phone__icontains=search)
                )
                # O CPF é gravado só com dígitos; digitado com máscara ("529.982",
                # "247-25") o ILIKE do texto não achava ninguém.
                if CPF_LIKE_SEARCH.fullmatch(search):
                    query |= models.Q(cpf__icontains=normalize_cpf(search))
                clients = clients.filter(query).distinct()

            # Ordenar para evitar warning de paginação
            clients = clients.order_by('id')

            # Paginação
            paginator = Paginator(clients, page_size)
            try:
                page_obj = paginator.page(page)
            except EmptyPage:
                return Response({"error": "Página não encontrada"}, status=404)

            data = []
            for client in page_obj.object_list:
                data.append(_client_summary(client))

            response = {
                "count": paginator.count,
                "page": page,
                "page_size": page_size,
                "total_pages": paginator.num_pages,
                "clients": data,
            }

            return Response(response)

        except Exception as e:
            return Response(
                {"error": f"Erro ao listar clientes: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class PasswordResetAPIView(APIView):
    permission_classes = [AllowAny]
    serializer_class = PasswordResetSerializer

    def post(self, request):
        """Reset de senha via API"""
        old_password = request.data.get("old_password")
        new_password = request.data.get("new_password")

        if not old_password or not new_password:
            return Response(
                {"error": "Senha antiga e nova são obrigatórias"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = request.user
            if not user.check_password(old_password):
                return Response(
                    {"error": "Senha antiga inválida"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            user.set_password(new_password)
            user.save()

            return Response(
                {
                    "success": True,
                    "message": "Senha alterada com sucesso",
                    "new_password": new_password,
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao resetar senha: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["auth"],
    summary="Dados do usuário logado",
    description="Retorna todos os dados disponíveis do usuário autenticado",
    responses={
        200: {
            "description": "Dados do usuário logado",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "user": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "username": {"type": "string"},
                        "email": {"type": "string"},
                        "first_name": {"type": "string"},
                        "last_name": {"type": "string"},
                        "is_active": {"type": "boolean"},
                        "date_joined": {"type": "string", "format": "date-time"},
                        "last_login": {"type": "string", "format": "date-time"},
                        "person": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer"},
                                "name": {"type": "string"},
                                "cpf": {"type": "string"},
                                "person_type": {
                                    "type": "object",
                                    "properties": {
                                        "id": {"type": "integer"},
                                        "type": {"type": "string"},
                                    },
                                },
                                "contacts": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "integer"},
                                            "email": {"type": "string"},
                                            "phone": {"type": "string"},
                                        },
                                    },
                                },
                                "addresses": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "integer"},
                                            "cep": {"type": "string"},
                                            "rua": {"type": "string"},
                                            "numero": {"type": "string"},
                                            "bairro": {"type": "string"},
                                            "complemento": {"type": "string"},
                                            "cidade": {
                                                "type": "object",
                                                "properties": {
                                                    "id": {"type": "integer"},
                                                    "name": {"type": "string"},
                                                    "uf": {"type": "string"},
                                                },
                                            },
                                        },
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
        401: {"description": "Usuário não autenticado"},
    },
    examples=[
        OpenApiExample(
            "Dados do usuário",
            value={
                "success": True,
                "user": {
                    "id": 1,
                    "username": "12345678901",
                    "email": "joao@email.com",
                    "first_name": "João",
                    "last_name": "Silva",
                    "is_active": True,
                    "date_joined": "2024-01-15T10:30:00Z",
                    "last_login": "2024-01-20T14:45:00Z",
                    "person": {
                        "id": 1,
                        "name": "JOÃO SILVA",
                        "cpf": "12345678901",
                        "person_type": {
                            "id": 1,
                            "type": "ATENDENTE",
                        },
                        "contacts": [
                            {
                                "id": 1,
                                "email": "joao@email.com",
                                "phone": "(11) 99999-9999",
                            }
                        ],
                        "addresses": [
                            {
                                "id": 1,
                                "cep": "01234-567",
                                "rua": "Rua das Flores",
                                "numero": "123",
                                "bairro": "Centro",
                                "cidade": {
                                    "id": 1,
                                    "name": "São Paulo",
                                    "uf": "SP",
                                },
                            }
                        ],
                    },
                },
            },
            response_only=True,
            status_codes=["200"],
        )
    ],
)
class GetUserMeAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Retorna dados completos do usuário logado"""
        try:
            user = request.user

            # Dados básicos do usuário
            user_data = {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "is_active": user.is_active,
                "date_joined": (
                    user.date_joined.isoformat() if user.date_joined else None
                ),
                "last_login": user.last_login.isoformat() if user.last_login else None,
            }

            # Dados da pessoa (se existir)
            try:
                person = user.person
                if person:
                    # Dados do tipo de pessoa
                    person_type_data = None
                    if person.person_type:
                        person_type_data = {
                            "id": person.person_type.id,
                            "type": person.person_type.type,
                        }

                    # Contatos da pessoa (apenas o mais recente)
                    contact = person.contacts.order_by("-date_created", "-id").first()
                    contacts_data = []
                    if contact:
                        contacts_data.append(
                            {
                                "id": contact.id,
                                "email": contact.email,
                                "phone": contact.phone,
                            }
                        )

                    # Endereços da pessoa (apenas o mais recente)
                    address = person.personsadresses_set.order_by(
                        "-date_created"
                    ).first()
                    addresses_data = []
                    if address:
                        city_data = None
                        if address.city:
                            city_data = {
                                "id": address.city.id,
                                "name": address.city.name,
                                "uf": address.city.uf,
                            }

                        addresses_data.append(
                            {
                                "id": address.id,
                                "cep": address.cep,
                                "rua": address.street,
                                "numero": address.number,
                                "bairro": address.neighborhood,
                                "complemento": address.complemento or "",
                                "cidade": city_data,
                            }
                        )

                    user_data["person"] = {
                        "id": person.id,
                        "name": person.name,
                        "cpf": person.cpf,
                        "person_type": person_type_data,
                        "contacts": contacts_data,
                        "addresses": addresses_data,
                    }
                else:
                    user_data["person"] = None

            except Exception as e:
                return Response(
                    {"error": f"Erro ao buscar dados da pessoa: {str(e)}"},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

            return Response(
                {
                    "success": True,
                    "user": user_data,
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao buscar dados do usuário: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ClientDeleteAPIView(APIView):
    """Excluir cliente (admin only)"""

    permission_classes = [IsAuthenticated]

    def delete(self, request, person_id):
        try:
            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            if not is_admin:
                return Response(
                    {"error": "Apenas administradores podem excluir clientes."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            try:
                person = Person.objects.get(id=person_id, person_type__type="CLIENTE")
            except Person.DoesNotExist:
                return Response(
                    {"error": "Cliente não encontrado."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            person_name = person.name
            person.contacts.all().delete()
            person.personsadresses_set.all().delete()
            person.delete()

            return Response(
                {
                    "success": True,
                    "message": f"Cliente '{person_name}' excluído com sucesso.",
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao excluir cliente: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["accounts"],
    summary="Conferir CPF",
    description=(
        "Confere os dígitos do CPF e informa se já existe cadastro. Responde sempre 200, "
        "para o formulário avisar enquanto o atendente digita."
    ),
    parameters=[
        OpenApiParameter(
            name="cpf",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="CPF com ou sem máscara",
            required=False,
        )
    ],
    responses={
        200: {
            "type": "object",
            "properties": {
                "valid": {"type": "boolean"},
                "normalized": {"type": "string"},
                "formatted": {"type": "string"},
                "exists": {"type": "boolean"},
                "person": {
                    "type": "object",
                    "nullable": True,
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string"},
                        "is_infant": {"type": "boolean"},
                    },
                },
                "message": {"type": "string"},
            },
        }
    },
)
class ClientValidateCPFAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        cpf_raw = request.GET.get("cpf", "")
        cpf = "" if is_placeholder_cpf(cpf_raw) else normalize_cpf(cpf_raw)
        valid = validate_cpf(cpf)
        person = Person.objects.filter(cpf=cpf).first() if valid else None

        if not cpf_raw.strip():
            message = "Informe o CPF."
        elif not valid:
            message = "CPF inválido. Verifique os dígitos."
        elif person:
            message = f"CPF já cadastrado para {person.name}."
        else:
            message = "CPF válido."

        return Response(
            {
                "valid": valid,
                "normalized": cpf,
                "formatted": format_cpf(cpf),
                "exists": person is not None,
                "person": (
                    {"id": person.id, "name": person.name, "is_infant": person.is_infant}
                    if person
                    else None
                ),
                "message": message,
            }
        )


class ClientUpdateCPFAPIView(APIView):
    """Editar CPF de cliente (admin only)"""

    permission_classes = [IsAuthenticated]

    def put(self, request, person_id):
        try:
            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            if not is_admin:
                return Response(
                    {"error": "Apenas administradores podem editar CPF."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            person = (
                Person.objects.select_related("person_type").filter(id=person_id).first()
            )
            if person is None:
                return Response(
                    {"error": "Cliente não encontrado."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if not is_client(person):
                return Response(
                    {"error": EMPLOYEE_NOT_EDITABLE_HERE},
                    status=status.HTTP_403_FORBIDDEN,
                )

            new_cpf = normalize_cpf(request.data.get("cpf"))
            if not validate_cpf(new_cpf):
                return Response(
                    {"error": "CPF inválido. Verifique os dígitos."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            existing = cpf_owner(new_cpf, exclude=person)
            if existing:
                return cpf_taken_response(existing)

            person.cpf = new_cpf
            person.updated_by = request.user
            person.save()

            return Response(
                {
                    "success": True,
                    "message": "CPF atualizado com sucesso.",
                    "cpf": new_cpf,
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao atualizar CPF: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


EMPLOYEE_NOT_EDITABLE_HERE = (
    "Funcionários não são editados na tela de clientes. Use a tela Funcionários."
)
CPF_CHANGE_ELSEWHERE = (
    "O CPF não é trocado nesta edição. Use a opção Editar CPF (administrador)."
)


def _text(value):
    return (value or "").strip() if isinstance(value, str) else ""


@extend_schema(
    tags=["accounts"],
    summary="Editar cliente",
    description=(
        "Edita nome, telefone, e-mail e endereço de um cliente pelo id. Campo ausente "
        "fica como está. O CPF não muda aqui (use update-cpf): o do próprio cliente, "
        "vazio ou o identificador de criança são aceitos e ignorados; o CPF de outra "
        "pessoa dá 409 cpf_ja_cadastrado; outro CPF dá 400 cpf_alterado. Funcionário: 403."
    ),
    request=ClientUpdateSerializer,
)
class ClientUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def put(self, request, person_id):
        person = get_object_or_404(
            Person.objects.select_related("person_type"), id=person_id
        )
        if not is_client(person):
            return Response(
                {"error": EMPLOYEE_NOT_EDITABLE_HERE}, status=status.HTTP_403_FORBIDDEN
            )

        serializer = ClientUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"error": "Dados inválidos", "details": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = serializer.validated_data

        cpf_raw = data.get("cpf")
        if cpf_raw and not is_placeholder_cpf(cpf_raw):
            cpf = normalize_cpf(cpf_raw)
            # O identificador de criança tem dígitos ("CRIANCA-0A1B…" → "01…"):
            # lido como CPF, os dígitos que o formulário tirasse dele passariam
            # por "o CPF do próprio cliente".
            stored = "" if is_placeholder_cpf(person.cpf) else normalize_cpf(person.cpf)
            if cpf and cpf != stored:
                owner = cpf_owner(cpf, exclude=person) if validate_cpf(cpf) else None
                if owner:
                    return cpf_taken_response(owner)
                return Response(
                    {"error": CPF_CHANGE_ELSEWHERE, "code": "cpf_alterado"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        contact = _latest_dated_or_highest_id(person.contacts.all())
        address = _latest_dated_or_highest_id(
            person.personsadresses_set.select_related("city")
        )

        address_keys = ("cep", "rua", "numero", "bairro", "cidade", "complemento")
        new_address = None
        if any(key in data for key in address_keys):
            current = {
                "cep": address.cep if address else "",
                "rua": address.street if address else "",
                "numero": address.number if address else "",
                "bairro": address.neighborhood if address else "",
                "cidade": address.city.name if address and address.city else "",
                "complemento": address.complemento if address else "",
            }
            current = {key: value or "" for key, value in current.items()}
            merged = {
                key: _text(data[key]) if key in data else current[key] for key in address_keys
            }
            # A cidade vem digitada em qualquer caixa; a gravada é maiúscula.
            if merged["cidade"].upper() == current["cidade"].upper():
                merged["cidade"] = current["cidade"]
            if merged != current and any(merged.values()):
                if not merged["cidade"]:
                    return Response(
                        {"error": "Informe a cidade do endereço."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                new_address = merged

        with transaction.atomic():
            nome = _text(data.get("nome"))
            if nome and nome.upper() != person.name:
                person.name = nome.upper()
                person.updated_by = request.user
                person.save()

            # Uma linha de contato guarda telefone e e-mail juntos e a tela mostra
            # a mais recente: a nova linha leva o que não foi editado, senão
            # trocar o telefone apagaria o e-mail mostrado.
            if "telefone" in data or "email" in data:
                phone = (
                    _text(data.get("telefone"))
                    if "telefone" in data
                    else (contact.phone if contact else "")
                ) or None
                email = (
                    _text(data.get("email")) if "email" in data else (contact.email if contact else "")
                ) or None
                current_pair = (
                    (contact.phone or None, contact.email or None) if contact else (None, None)
                )
                if (phone, email) != current_pair and (phone or email):
                    PersonsContacts.objects.create(
                        person=person, phone=phone, email=email, created_by=request.user
                    )

            if new_address:
                city = City.objects.filter(name__iexact=new_address["cidade"]).first()
                if city is None:
                    city = City.objects.create(
                        name=new_address["cidade"].upper(),
                        uf="SP",
                        code="0000",
                        created_by=request.user,
                    )
                PersonsAdresses.objects.create(
                    person=person,
                    street=new_address["rua"],
                    number=new_address["numero"],
                    cep=new_address["cep"],
                    neighborhood=new_address["bairro"],
                    complemento=new_address["complemento"],
                    city=city,
                    created_by=request.user,
                )

        person = Person.objects.prefetch_related(
            "contacts", "personsadresses_set__city"
        ).get(id=person.id)
        return Response(
            {
                "success": True,
                "message": "Cliente atualizado com sucesso",
                "client": _client_summary(person),
            }
        )

    def patch(self, request, person_id):
        return self.put(request, person_id)
