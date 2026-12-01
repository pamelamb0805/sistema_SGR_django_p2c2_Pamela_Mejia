
from datetime import datetime

from django.db.models import Q


TIPOS_TEXTO = (
    "CharField",
    "TextField",
    "EmailField",
    "SlugField",
    "URLField",
)


def consulta_busqueda_general(queryset, termino):
    """
    Construye una condición Q para buscar libremente en los campos
    de texto del modelo, sus relaciones directas y sus identificadores.
    No filtra el queryset: permite combinarla con búsquedas existentes.
    """
    termino = (termino or "").strip()

    if not termino:
        return Q()

    modelo = queryset.model
    consulta = Q()

    # Permite buscar identificadores numéricos escritos como #129.
    identificador = termino.lstrip("#").strip()

    for campo in modelo._meta.get_fields():
        if not getattr(campo, "concrete", False):
            continue

        nombre = campo.name
        tipo = campo.get_internal_type()

        if campo.primary_key and identificador.isdigit():
            consulta |= Q(**{nombre: int(identificador)})

        if tipo in TIPOS_TEXTO:
            consulta |= Q(**{f"{nombre}__icontains": termino})

        # Busca también en los campos de texto de las relaciones FK.
        if campo.is_relation and campo.many_to_one:
            if identificador.isdigit():
                consulta |= Q(**{f"{nombre}_id": int(identificador)})

            modelo_relacionado = campo.related_model

            for relacionado in modelo_relacionado._meta.get_fields():
                if (
                    getattr(relacionado, "concrete", False)
                    and relacionado.get_internal_type() in TIPOS_TEXTO
                ):
                    consulta |= Q(
                        **{
                            f"{nombre}__{relacionado.name}__icontains": termino
                        }
                    )

    # También permite buscar fechas en formatos habituales.
    for formato in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            fecha = datetime.strptime(termino, formato).date()
        except ValueError:
            continue

        for campo in modelo._meta.get_fields():
            if (
                getattr(campo, "concrete", False)
                and campo.get_internal_type() == "DateField"
            ):
                consulta |= Q(**{campo.name: fecha})
        break

    return consulta


def busqueda_general(queryset, termino):
    """
    Aplica la búsqueda general directamente a un queryset.
    """
    termino = (termino or "").strip()

    if not termino:
        return queryset

    consulta = consulta_busqueda_general(queryset, termino)

    return queryset.filter(consulta).distinct()
