"""
Vistas de organizations.
- Lectura: Administrador, Coordinador y Delegado (este último solo su delegación).
- Escritura: solo Administrador (RF-001, RF-002, RF-003).
Cada entidad usa UNA plantilla (templates/organization/<entidad>_.html) con
la variable `modo`: 'lista', 'form' o 'detalle'.
"""
from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from core.exceptions import ReglaNegocioError
from core.mixins import (
    ROLES_CONFIGURACION, ROLES_SUPERVISION, AccionPostView, AmbitoDelegacionMixin, GuardarMixin,
    ModoMixin, RolRequeridoMixin, errores_form as _errores,
)
from core.mixins import ModalFormPageMixin

from .forms import AccesoForm, CargoForm, DelegacionForm, FuncionarioForm, ItemMedibleForm, RolForm, UsuarioAdminForm
from .models import (
    Cargo,
    Delegacion,
    Funcionario,
    ItemMedible,
    ItemMedibleVersion,
    Rol,
    Usuario,
)
from .services import (
    CRUDCargo,
    CRUDDelegacion,
    CRUDFuncionario,
    CRUDRol,
    Seguridad,
    _validar_delegaciones_asignables,
)
from django.db import transaction

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from openpyxl import Workbook

from core.mixins import (
    filtrar_por_ambito,
    tiene_rol,
    tiene_permiso,
    auditar,
)
from core.pagination import PageSizeMixin
from django.utils import timezone
from core.reporting import incorporar_metadatos_informe
from core.reporting import informe_excel
from core.decorators import permiso_requerido
from core.exportacion_pdf import exportar_excel_a_pdf
from core.busquedas import consulta_busqueda_general

# ---------------------------------------------------------------------------
# Bloques reutilizables
# ---------------------------------------------------------------------------
class LecturaMixin(RolRequeridoMixin):
    roles_permitidos = ROLES_SUPERVISION



class EscrituraMixin(RolRequeridoMixin):
    roles_permitidos = ROLES_CONFIGURACION


def _filtrar_usuarios_por_estado(queryset, estado):
    """
    Aplica el mismo criterio de estado que utiliza Usuario.is_active.
    """
    if estado == "ACTIVO":
        return queryset.filter(
            activo_acceso=True,
        ).filter(
            Q(is_superuser=True)
            | Q(funcionario__estado=Funcionario.ESTADO_ACTIVO)
        )

    if estado == "INACTIVO":
        return queryset.filter(
            Q(activo_acceso=False)
            | (
                Q(is_superuser=False)
                & (
                    Q(funcionario__estado=Funcionario.ESTADO_INACTIVO)
                    | Q(funcionario__isnull=True)
                )
            )
        )

    return queryset

# ---------------------------------------------------------------------------
# Delegaciones
# ---------------------------------------------------------------------------
class DelegacionListView(PageSizeMixin, LecturaMixin, AmbitoDelegacionMixin, ModoMixin, ListView):
    permisos_permitidos = ('delegaciones.ver',)
    model = Delegacion
    template_name = "organization/delegacion_.html"
    context_object_name = "delegaciones"
    ambito_campo = "id_delegacion"
    paginate_by = 10
    page_size_session_key = "delegacion_page_size"
    titulo = "Delegaciones"

    def get_queryset(self):
        qs = super().get_queryset()
        q = self.request.GET.get("q", "").strip()
        estado = self.request.GET.get("estado", "")

        if q:
            consulta = (
                Q(codigo__icontains=q)
                | Q(nombre__icontains=q)
                | Q(direccion__icontains=q)
                | Q(comuna__icontains=q)
                | Q(ambito__icontains=q)
            )

            consulta |= consulta_busqueda_general(qs, q)
            qs = qs.filter(consulta).distinct()

        if estado:
            qs = qs.filter(estado=estado)

        return qs

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        contexto.update(
            q=self.request.GET.get("q", ""),
            estado_sel=self.request.GET.get("estado", ""),
            total_resultados=self.get_queryset().count(),
            estados=Delegacion.ESTADOS,
        )

        return contexto

class DelegacionCreateView(
    EscrituraMixin,
    ModalFormPageMixin,
    ModoMixin,
    GuardarMixin,
    CreateView,
):
    permisos_permitidos = ('delegaciones.editar',)
    model = Delegacion
    form_class = DelegacionForm
    template_name = "organization/delegacion_.html"
    modo, titulo = "form", "Nueva delegación"
    success_url_name = "organizations:delegacion_list"
    mensaje_exito = "Delegación creada y disponible en filtros y asignaciones."
    list_view_class = DelegacionListView

    def guardar(self, form):
        self.object = CRUDDelegacion.crear_delegacion(
            form.instance, self.request.user
        )


class DelegacionUpdateView(
    EscrituraMixin,
    AmbitoDelegacionMixin,
    ModalFormPageMixin,
    ModoMixin,
    GuardarMixin,
    UpdateView,
):
    permisos_permitidos = ('delegaciones.editar',)
    model = Delegacion
    form_class = DelegacionForm
    template_name = "organization/delegacion_.html"
    context_object_name = "delegacion"
    ambito_campo = "id_delegacion"

    modo = "form"
    titulo = "Editar delegación"

    success_url_name = "organizations:delegacion_list"
    mensaje_exito = "Delegación actualizada."

    list_view_class = DelegacionListView

    def guardar(self, form):
        self.object = CRUDDelegacion.modificar_delegacion(
            form.instance,
            self.request.user,
        )

class DelegacionToggleView(AccionPostView):
    permisos_permitidos = ('delegaciones.editar',)
    redirect_name = "organizations:delegacion_list"

    def get_objeto(self, pk):
        delegaciones_autorizadas = filtrar_por_ambito(
            Delegacion.objects.all(),
            self.request.user,
            "id_delegacion",
        )

        return get_object_or_404(
            delegaciones_autorizadas,
            pk=pk,
        )

    def accion(self, request, objeto):
        CRUDDelegacion.activar_desactivar_delegacion(
            objeto,
            request.user,
        )

        estado = (
            "activada"
            if objeto.activa
            else "desactivada"
        )

        return (
            f"Delegación «{objeto.nombre}» {estado} correctamente."
        )
# ---------------------------------------------------------------------------
# Cargos e ítems medibles
# ---------------------------------------------------------------------------
class CargoListView(PageSizeMixin, LecturaMixin, ModoMixin, ListView):
    permisos_permitidos = ('cargos.ver',)
    model = Cargo
    template_name = "organization/cargo_.html"
    context_object_name = "cargos"
    paginate_by = 10
    page_size_session_key = "cargo_page_size"
    titulo = "Cargos y funciones"

    def get_queryset(self):
        qs = super().get_queryset().prefetch_related("items")
        q = self.request.GET.get("q", "").strip()

        if q:
            consulta = Q(nombre_cargo__icontains=q)
            consulta |= consulta_busqueda_general(qs, q)
            qs = qs.filter(consulta).distinct()

        return qs

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)
        contexto["q"] = self.request.GET.get("q", "")

        return contexto





class CargoDetailView(LecturaMixin, ModoMixin, DetailView):
    """Detalle del cargo y administración de sus ítems medibles."""
    permisos_permitidos = ('cargos.ver',)

    model = Cargo
    template_name = "organization/cargo_.html"
    context_object_name = "cargo"
    modo = "detalle"

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        items = self.object.items.all().order_by(
            "nombre_item",
        )

        contexto.update({
            "titulo": f"Cargo: {self.object.nombre_cargo}",
            "items": items,
            "item_form": ItemMedibleForm(),
            "total_items": items.count(),
            "total_items_vigentes": items.filter(
                vigencia=True,
            ).count(),
            "puede_editar": tiene_rol(
                self.request.user,
                *ROLES_CONFIGURACION,
            ),
        })

        return contexto


class CargoCreateView(EscrituraMixin, ModalFormPageMixin, ModoMixin, GuardarMixin, CreateView):
    permisos_permitidos = ('cargos.editar',)
    model = Cargo
    form_class = CargoForm
    template_name = "organization/cargo_.html"
    modo, titulo = "form", "Nuevo cargo"
    success_url_name = "organizations:cargo_list"
    mensaje_exito = "Cargo creado."
    list_view_class = CargoListView

    def guardar(self, form):
        self.object = CRUDCargo.crear_cargo(form.instance, self.request.user)

    def get_success_url(self):
        return reverse("organizations:cargo_detail", args=[self.object.pk])


class CargoUpdateView(EscrituraMixin, ModalFormPageMixin, ModoMixin, GuardarMixin, UpdateView):
    permisos_permitidos = ('cargos.editar',)
    model = Cargo
    form_class = CargoForm
    template_name = "organization/cargo_.html"
    modo, titulo = "form", "Editar cargo"
    success_url_name = "organizations:cargo_list"
    mensaje_exito = "Cargo actualizado."
    list_view_class = CargoListView

    def guardar(self, form):
        self.object = CRUDCargo.modificar_cargo(form.instance, self.request.user)


class CargoDeleteView(AccionPostView):
    permisos_permitidos = ('cargos.editar',)
    redirect_name = "organizations:cargo_list"

    def get_objeto(self, pk):
        return get_object_or_404(Cargo, pk=pk)

    def accion(self, request, objeto):
        CRUDCargo.eliminar_cargo(objeto, request.user)
        return "Cargo eliminado."

    def get_redirect(self, objeto):
        # Si falló, volver al detalle; si se eliminó, a la lista
        return reverse("organizations:cargo_list") if not Cargo.objects.filter(pk=objeto.pk).exists() \
            else reverse("organizations:cargo_detail", args=[objeto.pk])




class ItemCreateView(EscrituraMixin, View):
    permisos_permitidos = ("items.editar",)
    roles_permitidos = ()
    http_method_names = ["post"]

    def post(self, request, pk):
        cargo = get_object_or_404(
            Cargo,
            pk=pk,
        )

        form = ItemMedibleForm(request.POST)

        if form.is_valid():
            item = form.save(commit=False)
            item.cargo = cargo

            try:
                CRUDCargo.crear_item(
                    item,
                    actor=request.user,
                )

                messages.success(
                    request,
                    "Ítem medible creado correctamente. "
                    "Se registró su primera versión histórica.",
                )

            except ReglaNegocioError as exc:
                messages.error(
                    request,
                    str(exc),
                )

        else:
            messages.error(
                request,
                _errores(form),
            )

        return redirect(
            "organizations:cargo_detail",
            pk=cargo.pk,
        )


class ItemToggleView(AccionPostView):
    permisos_permitidos = ("items.editar",)
    roles_permitidos = ()
    redirect_name = "organizations:cargo_list"

    def get_objeto(self, pk):
        return get_object_or_404(
            ItemMedible.objects.select_related("cargo"),
            pk=pk,
        )

    def accion(self, request, objeto):
        CRUDCargo.cambiar_vigencia_item(
            objeto,
            request.user,
        )

        estado = (
            "vigente"
            if objeto.vigencia
            else "no vigente"
        )

        return (
            f"Ítem «{objeto.nombre_item}» "
            f"marcado como {estado}."
        )

    def get_redirect(self, objeto):
        return reverse(
            "organizations:cargo_detail",
            args=[objeto.cargo_id],
        )
class ItemHistorialView(LecturaMixin, DetailView):
    permisos_permitidos = ("items.ver",)
    model = ItemMedible
    template_name = "organization/item_historial.html"
    context_object_name = "item"

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        versiones = (
            ItemMedibleVersion.objects
            .filter(objeto_id=self.object.pk)
            .select_related("creado_por")
            .order_by("-numero_version")
        )

        contexto["versiones"] = versiones
        contexto["total_versiones"] = versiones.count()
        contexto["titulo"] = (
            f"Historial del ítem: {self.object.nombre_item}"
        )

        return contexto
# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------

class RolListView(PageSizeMixin, LecturaMixin, ModoMixin, ListView):
    model = Rol
    template_name = "organization/rol_.html"
    context_object_name = "roles"
    paginate_by = 10
    page_size_session_key = "rol_page_size"
    titulo = "Roles y permisos"
    permisos_permitidos = ('roles.ver',)
    permisos_edicion = ("roles.editar",)

    def get_queryset(self):
        qs = super().get_queryset()

        q = self.request.GET.get("q", "").strip()
        alcance = self.request.GET.get("alcance", "").strip()

        if q:
            consulta = (
                Q(nombre_rol__icontains=q)
                | Q(descripcion__icontains=q)
            )

            consulta |= consulta_busqueda_general(qs, q)
            qs = qs.filter(consulta).distinct()

        if alcance:
            qs = qs.filter(
                alcance_autorizado=alcance
            )

        return qs.order_by("nombre_rol")

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        contexto.update({
            "q": self.request.GET.get("q", ""),
            "alcance_sel": self.request.GET.get("alcance", ""),
            "alcances": Rol._meta.get_field(
                "alcance_autorizado"
            ).choices,
            "total_resultados": self.get_queryset().count(),
        })

        return contexto


class RolCreateView(EscrituraMixin,ModalFormPageMixin, ModoMixin, GuardarMixin, CreateView):
    model = Rol
    form_class = RolForm
    template_name = "organization/rol_.html"
    modo, titulo = "form", "Nuevo rol"
    success_url_name = "organizations:rol_list"
    mensaje_exito = "Rol creado."
    list_view_class = RolListView
    permisos_permitidos = ('roles.editar',)

    def guardar(self, form):
        self.object = CRUDRol.crear_rol(form.instance, self.request.user)


class RolUpdateView(EscrituraMixin,ModalFormPageMixin, ModoMixin, GuardarMixin, UpdateView):
    model = Rol
    form_class = RolForm
    template_name = "organization/rol_.html"
    modo, titulo = "form", "Editar rol"
    success_url_name = "organizations:rol_list"
    mensaje_exito = "Rol actualizado."
    list_view_class = RolListView
    permisos_permitidos = ('roles.editar',)

    def guardar(self, form):
        self.object = CRUDRol.modificar_rol(form.instance, self.request.user)


class RolDeleteView(AccionPostView):
    redirect_name = "organizations:rol_list"
    permisos_permitidos = ('roles.editar',)

    def get_objeto(self, pk):
        return get_object_or_404(Rol, pk=pk)

    def accion(self, request, objeto):
        CRUDRol.eliminar_rol(objeto, request.user)
        return "Rol eliminado."


# ---------------------------------------------------------------------------
# Funcionarios
# ---------------------------------------------------------------------------

class FuncionarioListView(
    PageSizeMixin,
    LecturaMixin,
    AmbitoDelegacionMixin,
    ModoMixin,
    ListView,
):
    model = Funcionario
    template_name = "organization/funcionario_.html"
    context_object_name = "funcionarios"

    ambito_campo = "delegacion_id"

    paginate_by = 10
    page_size_session_key = "funcionario_page_size"

    titulo = "Funcionarios"

    permisos_permitidos = ('funcionarios.ver',)
    permisos_edicion = ("funcionarios.editar",)

    def get_queryset(self):
        qs = (
            super().get_queryset()
            .select_related(
                "cargo",
                "delegacion",
            )
            .prefetch_related(
                "funcionario_roles__rol",
            )
        )

        g = self.request.GET

        termino = g.get("q", "").strip()

        if termino:
            consulta = (
                Q(nombre__icontains=termino)
                | Q(
                    identificador_institucional__icontains=termino
                )
            )

            consulta |= consulta_busqueda_general(qs, termino)
            qs = qs.filter(consulta).distinct()
        
        if g.get("delegacion"):
            qs = qs.filter(
                delegacion_id=g["delegacion"]
            )

        if g.get("cargo"):
            qs = qs.filter(
                cargo_id=g["cargo"]
            )

        if g.get("estado"):
            qs = qs.filter(
                estado=g["estado"]
            )

        return qs

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        g = self.request.GET

        delegaciones = filtrar_por_ambito(
            Delegacion.objects.all(),
            self.request.user,
            "id_delegacion",
        )

        contexto.update(
            q=g.get("q", ""),
            delegacion_sel=g.get("delegacion", ""),
            cargo_sel=g.get("cargo", ""),
            estado_sel=g.get("estado", ""),
            delegaciones=delegaciones,
            cargos=Cargo.objects.all(),
            estados=Funcionario.ESTADOS,
            total_resultados=self.get_queryset().count(),
        )

        return contexto
    
class FuncionarioDetailView(
    LecturaMixin,
    AmbitoDelegacionMixin,
    ModoMixin,
    DetailView,
):
    model = Funcionario
    template_name = "organization/funcionario_.html"
    context_object_name = "funcionario"

    ambito_campo = "delegacion_id"
    modo = "detalle"

    permisos_permitidos = ('funcionarios.ver',)
    permisos_edicion = ("funcionarios.editar",)

    def get_context_data(self, **kwargs):
        contexto = super().get_context_data(**kwargs)

        usuario = getattr(
            self.object,
            "usuario",
            None,
        )

        puede_gestionar_acceso = (
            tiene_rol(
                self.request.user,
                *ROLES_CONFIGURACION,
            )
            or tiene_permiso(
                self.request.user,
                "usuarios.editar",
            )
        )

        contexto.update(
            titulo=f"Funcionario: {self.object.nombre}",
            roles_asignados=(
                self.object.funcionario_roles
                .select_related("rol")
            ),
            usuario_acceso=usuario,
            acceso_form=(
                AccesoForm(
                    usuario=usuario,
                    actor=self.request.user,
                )
                if puede_gestionar_acceso
                else None
            ),
        )

        return contexto
    
class FuncionarioCreateView(
    EscrituraMixin,
    ModalFormPageMixin,
    ModoMixin,
    GuardarMixin,
    CreateView,
):
    model = Funcionario
    form_class = FuncionarioForm

    template_name = "organization/funcionario_.html"

    modo = "form"
    titulo = "Nuevo funcionario"

    success_url_name = "organizations:funcionario_list"
    mensaje_exito = "Funcionario registrado."

    list_view_class = FuncionarioListView

    permisos_permitidos = ('funcionarios.editar',)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["actor"] = self.request.user
        return kwargs

    def guardar(self, form):
        self.object = CRUDFuncionario.crear_funcionario(
            form.instance,
            form.cleaned_data["roles"],
            self.request.user,
        )

    def get_success_url(self):
        return reverse(
            "organizations:funcionario_detail",
            args=[self.object.pk],
        )

class FuncionarioUpdateView(
    EscrituraMixin,
    AmbitoDelegacionMixin,
    ModalFormPageMixin,
    ModoMixin,
    GuardarMixin,
    UpdateView,
):
    model = Funcionario
    form_class = FuncionarioForm

    template_name = "organization/funcionario_.html"

    ambito_campo = "delegacion_id"

    modo = "form"
    titulo = "Editar funcionario"

    success_url_name = "organizations:funcionario_list"
    mensaje_exito = "Funcionario actualizado."

    list_view_class = FuncionarioListView

    permisos_permitidos = ('funcionarios.editar',)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["actor"] = self.request.user
        return kwargs

    def guardar(self, form):
        self.object = CRUDFuncionario.modificar_funcionario(
            form.instance,
            form.cleaned_data["roles"],
            self.request.user,
        )

    def get_success_url(self):
        return reverse(
            "organizations:funcionario_detail",
            args=[self.object.pk],
        )

class FuncionarioToggleView(AccionPostView):
    redirect_name = "organizations:funcionario_list"

    permisos_permitidos = ('funcionarios.editar',)

    def get_objeto(self, pk):
        funcionarios = filtrar_por_ambito(
            Funcionario.objects.all(),
            self.request.user,
            "delegacion_id",
        )

        return get_object_or_404(
            funcionarios,
            pk=pk,
        )

    def accion(self, request, objeto):
        CRUDFuncionario.cambiar_estado(
            objeto,
            request.user,
        )

        return (
            f"Funcionario «{objeto.nombre}» "
            f"{'activado' if objeto.activo else 'desactivado'}."
        )

class FuncionarioAccesoView(EscrituraMixin, View):
    """
    Crea o actualiza el acceso de un funcionario.

    Comprueba el ámbito autorizado, valida las delegaciones,
    registra auditoría de los cambios y nunca almacena
    contraseñas en texto plano ni en los eventos de auditoría.
    """

    http_method_names = ["post"]

    permisos_permitidos = ('usuarios.editar',)

    def post(self, request, pk):

        funcionarios = filtrar_por_ambito(
            Funcionario.objects.select_related(
                "delegacion",
            ),
            request.user,
            "delegacion_id",
        )

        funcionario = get_object_or_404(
            funcionarios,
            pk=pk,
        )

        usuario = getattr(
            funcionario,
            "usuario",
            None,
        )

        form = AccesoForm(
            request.POST,
            usuario=usuario,
            actor=request.user,
        )

        if not form.is_valid():
            messages.error(
                request,
                _errores(form),
            )

            return redirect(
                "organizations:funcionario_detail",
                pk=funcionario.pk,
            )

        try:
            email = (
                form.cleaned_data["email"]
                .strip()
                .lower()
            )

            delegaciones = list(
                form.cleaned_data[
                    "delegaciones_autorizadas"
                ]
            )

            delegaciones_existentes_ids = (
                set(
                    usuario.delegaciones_autorizadas.values_list(
                        "pk",
                        flat=True,
                    )
                )
                if usuario
                else set()
            )

            Seguridad.validar_delegaciones(
                funcionario,
                delegaciones,
                delegaciones_existentes_ids=(
                    delegaciones_existentes_ids
                ),
                validar_principal=usuario is None,
            )

            _validar_delegaciones_asignables(
                request.user,
                delegaciones,
            )

            if usuario:

                if Usuario.objects.filter(
                    email__iexact=email
                ).exclude(
                    pk=usuario.pk
                ).exists():

                    raise ReglaNegocioError(
                        "Ese correo electrónico ya está registrado."
                    )

                with transaction.atomic():

                    anterior = {
                        "email": usuario.email,
                        "activo_acceso": usuario.activo_acceso,
                        "delegaciones_autorizadas": sorted(
                            delegaciones_existentes_ids
                        ),
                    }

                    usuario.email = email

                    if (
                        not funcionario.activo
                        or not funcionario.delegacion.activa
                    ):
                        usuario.activo_acceso = False

                    usuario.save(
                        update_fields=[
                            "email",
                            "activo_acceso",
                        ]
                    )

                    usuario.delegaciones_autorizadas.set(
                        delegaciones
                    )

                    nuevas_delegaciones_ids = sorted(
                        usuario.delegaciones_autorizadas.values_list(
                            "pk",
                            flat=True,
                        )
                    )

                    nuevo = {
                        "email": usuario.email,
                        "activo_acceso": usuario.activo_acceso,
                        "delegaciones_autorizadas": (
                            nuevas_delegaciones_ids
                        ),
                    }

                    if anterior != nuevo:
                        auditar(
                            request.user,
                            "MODIFICAR_ACCESO",
                            "usuario",
                            usuario.pk,
                            anterior,
                            nuevo,
                        )

                    password = form.cleaned_data.get(
                        "password1"
                    )

                    if password:
                        Seguridad.cambiar_contrasenia(
                            usuario,
                            password,
                            request.user,
                        )

                messages.success(
                    request,
                    "Acceso actualizado correctamente.",
                )

            else:

                Seguridad.crear_usuario(
                    funcionario=funcionario,
                    username=form.cleaned_data["username"],
                    password=form.cleaned_data["password1"],
                    actor=request.user,
                    email=email,
                    delegaciones=delegaciones,
                )

                messages.success(
                    request,
                    "Acceso creado correctamente.",
                )

        except ReglaNegocioError as exc:

            messages.error(
                request,
                str(exc),
            )

        return redirect(
            "organizations:funcionario_detail",
            pk=funcionario.pk,
        )

class UsuarioListView(
    PageSizeMixin,
    EscrituraMixin,
    AmbitoDelegacionMixin,
    ModoMixin,
    ListView,
):
    model = Usuario

    template_name = "organization/usuario_.html"
    context_object_name = "usuarios"

    ambito_campo = "funcionario__delegacion_id"

    paginate_by = 15
    page_size_session_key = "usuario_page_size"

    permisos_permitidos = ('usuarios.ver',)
    permisos_edicion = ("usuarios.editar",)

    def get_queryset(self):
        queryset = (
            super().get_queryset()
            .select_related(
                "funcionario",
                "funcionario__cargo",
                "funcionario__delegacion",
            )
            .prefetch_related(
                "delegaciones_autorizadas",
                "funcionario__funcionario_roles__rol",
            )
            .order_by("username")
        )

        q = self.request.GET.get("q", "").strip()
        estado = self.request.GET.get("estado", "").strip()

        if q:
            consulta = (
                Q(username__icontains=q)
                | Q(email__icontains=q)
                | Q(funcionario__nombre__icontains=q)
                | Q(
                    funcionario__identificador_institucional__icontains=q
                )
                | Q(
                    funcionario__funcionario_roles__rol__nombre_rol__icontains=q
                )
            )

            consulta |= consulta_busqueda_general(queryset, q)
            queryset = queryset.filter(consulta).distinct()
        
        queryset = _filtrar_usuarios_por_estado(
            queryset,
            estado,
        )

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context.update({
            "q": self.request.GET.get("q", ""),
            "estado_sel": self.request.GET.get("estado", ""),
            "estados": [
                ("ACTIVO", "Activo"),
                ("INACTIVO", "Inactivo o pendiente"),
            ],
            "titulo": "Usuarios",
            "total_resultados": self.get_queryset().count(),
        })

        return context
class UsuarioCreateView(
    EscrituraMixin,
    ModalFormPageMixin,
    ModoMixin,
    GuardarMixin,
    CreateView,
):
    model = Usuario
    form_class = UsuarioAdminForm

    template_name = "organization/usuario_.html"

    modo = "form"
    titulo = "Crear usuario"

    success_url_name = "organizations:usuario_list"
    mensaje_exito = "Usuario creado correctamente."

    list_view_class = UsuarioListView

    permisos_permitidos = ('usuarios.editar',)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["actor"] = self.request.user
        return kwargs

    def guardar(self, form):
        self.object = Seguridad.guardar_usuario(
            form,
            self.request.user,
        )
class UsuarioUpdateView(
    EscrituraMixin,
    AmbitoDelegacionMixin,
    ModalFormPageMixin,
    ModoMixin,
    GuardarMixin,
    UpdateView,
):
    model = Usuario
    form_class = UsuarioAdminForm

    template_name = "organization/usuario_.html"

    ambito_campo = "funcionario__delegacion_id"

    modo = "form"
    titulo = "Editar usuario"

    success_url_name = "organizations:usuario_list"
    mensaje_exito = "Usuario actualizado correctamente."

    list_view_class = UsuarioListView

    permisos_permitidos = ('usuarios.editar',)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["actor"] = self.request.user
        return kwargs

    def guardar(self, form):
        self.object = Seguridad.guardar_usuario(
            form,
            self.request.user,
        )

class UsuarioToggleView(EscrituraMixin, AccionPostView):
    redirect_name = "organizations:usuario_list"

    permisos_permitidos = ('usuarios.editar',)

    def get_objeto(self, pk):
        usuarios = filtrar_por_ambito(
            Usuario.objects.all(),
            self.request.user,
            "funcionario__delegacion_id",
        )

        return get_object_or_404(
            usuarios,
            pk=pk,
        )

    def accion(self, request, objeto):
        Seguridad.cambiar_estado_acceso(
            objeto,
            request.user,
        )

        return (
            f"Acceso de {objeto.username} "
            f"{'habilitado' if objeto.activo_acceso else 'deshabilitado'}."
        )
# ---------------------------------------------------------------------------
# Exportaciones Excel de mantenedores
# ---------------------------------------------------------------------------


def _respuesta_excel(
    nombre_archivo,
    nombre_hoja,
    encabezados,
    filas,
    request=None,
):
    libro = Workbook()
    hoja = libro.active
    hoja.title = nombre_hoja
    hoja.append(encabezados)

    for fila in filas:
        hoja.append(fila)

    if request is not None:
        incorporar_metadatos_informe(
            libro,
            request,
            f"Informe de {nombre_hoja.lower()}",
        )

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )
    respuesta["Content-Disposition"] = (
        f'attachment; filename="{nombre_archivo}"'
    )
    respuesta["Cache-Control"] = "private, no-store"

    libro.save(respuesta)
    return respuesta


@permiso_requerido("delegaciones.ver")
@informe_excel("Informe de delegaciones")
def exportar_delegaciones_excel(request):
    queryset = filtrar_por_ambito(
        Delegacion.objects.all(),
        request.user,
        "id_delegacion",
    )

    q = request.GET.get("q", "").strip()
    estado = request.GET.get("estado", "")

    if q:
        consulta = (
            Q(codigo__icontains=q)
            | Q(nombre__icontains=q)
            | Q(direccion__icontains=q)
            | Q(comuna__icontains=q)
            | Q(ambito__icontains=q)
        )

        consulta |= consulta_busqueda_general(queryset, q)
        queryset = queryset.filter(consulta).distinct()

    if estado:
        queryset = queryset.filter(estado=estado)

    filas = [
        [
            d.codigo,
            d.nombre,
            d.direccion,
            d.comuna,
            d.ambito,
            d.estado,
        ]
        for d in queryset.order_by("nombre")
    ]

    return _respuesta_excel(
        "delegaciones_filtradas.xlsx",
        "Delegaciones",
        ["Código", "Nombre", "Dirección", "Comuna", "Ámbito", "Estado"],
        filas,
    )


@permiso_requerido("roles.ver")
@informe_excel("Informe de roles")
def exportar_roles_excel(request):
    queryset = Rol.objects.all()

    q = request.GET.get("q", "").strip()
    alcance = request.GET.get("alcance", "").strip()

    if q:
        consulta = (
            Q(nombre_rol__icontains=q)
            | Q(descripcion__icontains=q)
        )

        consulta |= consulta_busqueda_general(queryset, q)
        queryset = queryset.filter(consulta).distinct()

    if alcance:
        queryset = queryset.filter(
            alcance_autorizado=alcance
        )

    filas = [
        [
            rol.nombre_rol,
            rol.descripcion,
            ", ".join(rol.permisos or []),
            rol.get_alcance_autorizado_display(),
        ]
        for rol in queryset.order_by("nombre_rol")
    ]

    return _respuesta_excel(
        "roles_filtrados.xlsx",
        "Roles",
        ["Nombre", "Descripción", "Permisos", "Alcance autorizado"],
        filas,
    )


@permiso_requerido("usuarios.ver")
@informe_excel("Informe de usuarios")
def exportar_usuarios_excel(request):
    queryset = (
        Usuario.objects
        .select_related("funcionario", "funcionario__delegacion")
        .prefetch_related(
            "delegaciones_autorizadas",
            "funcionario__funcionario_roles__rol",
        )
        .order_by("username")
    )

    queryset = filtrar_por_ambito(
        queryset,
        request.user,
        "funcionario__delegacion_id",
    )

    q = request.GET.get("q", "").strip()
    estado = request.GET.get("estado", "").strip()

    if q:
        consulta = (
            Q(username__icontains=q)
            | Q(email__icontains=q)
            | Q(funcionario__nombre__icontains=q)
            | Q(
                funcionario__funcionario_roles__rol__nombre_rol__icontains=q
            )
        )

        consulta |= consulta_busqueda_general(queryset, q)
        queryset = queryset.filter(consulta).distinct()
    
    queryset = _filtrar_usuarios_por_estado(queryset, estado)

    filas = []

    for usuario in queryset:
        funcionario = usuario.funcionario
        delegaciones = []

        if funcionario and funcionario.delegacion_id:
            delegaciones.append(funcionario.delegacion.nombre)

        delegaciones.extend(
            usuario.delegaciones_autorizadas.values_list(
                "nombre",
                flat=True,
            )
        )

        roles = (
            funcionario.roles.values_list("nombre_rol", flat=True)
            if funcionario
            else []
        )

        filas.append([
            usuario.username,
            usuario.email or "",
            funcionario.nombre if funcionario else "",
            ", ".join(roles),
            ", ".join(dict.fromkeys(delegaciones)),
            "Activo" if usuario.is_active else "Inactivo",
        ])

    return _respuesta_excel(
        "usuarios_filtrados.xlsx",
        "Usuarios",
        [
            "Usuario",
            "Correo",
            "Funcionario",
            "Roles",
            "Delegaciones autorizadas",
            "Estado de acceso",
        ],
        filas,
    )


@permiso_requerido("items.ver")
@informe_excel("Informe de ítems medibles")
def exportar_items_excel(request, pk):
    cargo = get_object_or_404(Cargo, pk=pk)
    items = ItemMedible.objects.filter(
        cargo=cargo
    ).order_by("nombre_item")

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Ítems medibles"

    hoja.append([
        "Código",
        "Cargo",
        "Nombre del ítem",
        "Descripción",
        "Tipo",
        "Vigencia",
    ])

    for item in items:
        hoja.append([
            item.codigo,
            cargo.nombre_cargo,
            item.nombre_item,
            item.descripcion,
            item.tipo,
            "Vigente" if item.vigencia else "No vigente",
        ])

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )
    respuesta["Content-Disposition"] = (
        f'attachment; filename="items_cargo_{cargo.pk}.xlsx"'
    )
    respuesta["Cache-Control"] = "private, no-store"
    libro.save(respuesta)
    return respuesta


@permiso_requerido("funcionarios.ver")
@informe_excel("Informe de funcionarios")
def exportar_funcionarios_excel(request):
    queryset = filtrar_por_ambito(
        Funcionario.objects.select_related(
            "cargo",
            "delegacion",
        ).prefetch_related("funcionario_roles__rol"),
        request.user,
        "delegacion_id",
    )

    g = request.GET
    q = g.get("q", "").strip()

    if q:
        consulta = (
            Q(nombre__icontains=q)
            | Q(identificador_institucional__icontains=q)
        )

        consulta |= consulta_busqueda_general(queryset, q)
        queryset = queryset.filter(consulta).distinct()
    
    if g.get("delegacion"):
        queryset = queryset.filter(delegacion_id=g["delegacion"])

    if g.get("cargo"):
        queryset = queryset.filter(cargo_id=g["cargo"])

    if g.get("estado"):
        queryset = queryset.filter(estado=g["estado"])

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Funcionarios"

    hoja.append(["Informe de funcionarios"])
    hoja.append([
        "Generado",
        timezone.localtime().strftime("%d/%m/%Y %H:%M"),
    ])
    hoja.append([])
    hoja.append([
        "Identificador institucional",
        "Nombre",
        "Cargo",
        "Delegación",
        "Estado",
        "Roles",
    ])

    for funcionario in queryset.order_by("nombre"):
        roles = ", ".join(
            funcionario.funcionario_roles.values_list(
                "rol__nombre_rol",
                flat=True,
            )
        )

        hoja.append([
            funcionario.identificador_institucional,
            funcionario.nombre,
            funcionario.cargo.nombre_cargo,
            funcionario.delegacion.nombre,
            funcionario.estado,
            roles,
        ])

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )
    respuesta["Content-Disposition"] = (
        'attachment; filename="funcionarios_filtrados.xlsx"'
    )
    respuesta["Cache-Control"] = "private, no-store"
    libro.save(respuesta)
    return respuesta


@permiso_requerido("cargos.ver")
@informe_excel("Informe de cargos y funciones")
def exportar_cargos_excel(request):
    """Exporta cargos y sus funciones (ítems medibles)."""

    cargos = Cargo.objects.prefetch_related("items")

    q = request.GET.get("q", "").strip()
    if q:
        consulta = Q(nombre_cargo__icontains=q)
        consulta |= consulta_busqueda_general(cargos, q)
        cargos = cargos.filter(consulta).distinct()
    
    libro = Workbook()

    hoja_cargos = libro.active
    hoja_cargos.title = "Cargos"

    hoja_cargos.append(["Informe de cargos"])
    hoja_cargos.append([
        "Generado",
        timezone.localtime().strftime("%d/%m/%Y %H:%M"),
    ])
    hoja_cargos.append([])
    hoja_cargos.append([
        "ID",
        "Nombre del cargo",
        "Vigencia desde",
        "Vigencia hasta",
        "Vigente actualmente",
    ])

    for cargo in cargos.order_by("nombre_cargo"):
        hoja_cargos.append([
            cargo.pk,
            cargo.nombre_cargo,
            cargo.vigencia_desde.strftime("%d/%m/%Y")
            if cargo.vigencia_desde else "",
            cargo.vigencia_hasta.strftime("%d/%m/%Y")
            if cargo.vigencia_hasta else "Indefinida",
            "Sí" if cargo.vigente else "No",
        ])

    hoja_items = libro.create_sheet("Funciones")
    hoja_items.append([
        "Código",
        "Cargo",
        "Nombre de la función",
        "Descripción",
        "Tipo",
        "Vigencia",
    ])

    for cargo in cargos:
        for item in cargo.items.all().order_by("nombre_item"):
            hoja_items.append([
                item.codigo,
                cargo.nombre_cargo,
                item.nombre_item,
                item.descripcion,
                item.tipo,
                "Vigente" if item.vigencia else "No vigente",
            ])

    respuesta = HttpResponse(
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
    )
    respuesta["Content-Disposition"] = (
        'attachment; filename="cargos_y_funciones.xlsx"'
    )
    respuesta["Cache-Control"] = "private, no-store"
    libro.save(respuesta)
    return respuesta

# Exportaciones PDF institucionales.
def exportar_delegaciones_pdf(request):
    return exportar_excel_a_pdf(request, exportar_delegaciones_excel, "Informe de delegaciones", "delegaciones.pdf")


def exportar_roles_pdf(request):
    return exportar_excel_a_pdf(request, exportar_roles_excel, "Informe de roles", "roles.pdf")


def exportar_usuarios_pdf(request):
    return exportar_excel_a_pdf(request, exportar_usuarios_excel, "Informe de usuarios", "usuarios.pdf")


def exportar_items_pdf(request, pk):
    return exportar_excel_a_pdf(request, lambda req: exportar_items_excel(req, pk), "Informe de ítems medibles", f"items_cargo_{pk}.pdf")


def exportar_funcionarios_pdf(request):
    return exportar_excel_a_pdf(request, exportar_funcionarios_excel, "Informe de funcionarios", "funcionarios.pdf")


def exportar_cargos_pdf(request):
    return exportar_excel_a_pdf(request, exportar_cargos_excel, "Informe de cargos y funciones", "cargos.pdf")
