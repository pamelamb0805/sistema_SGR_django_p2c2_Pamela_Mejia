
from datetime import datetime

from django.db.models import Q


def busqueda_general(queryset, termino):
    """
    Busca el texto ingresado en los campos textuales del modelo,
    en los campos textuales de sus relaciones y por identificador.
    """
    termino = (termino or "").strip()

    if not termino:
        return queryset

    modelo = queryset.model
    consulta = Q()

    for campo in modelo._meta.get_fields():
        if not getattr(campo, "concrete", False):
            continue

        nombre = campo.name
        tipo = campo.get_internal_type()

        if campo.primary_key and termino.isdigit():
            consulta |= Q(**{nombre: int(termino)})
            continue

        if tipo in (
            "CharField",
            "TextField",
            "EmailField",
            "SlugField",
            "URLField",
        ):
            consulta |= Q(**{f"{nombre}__icontains": termino})

        elif campo.is_relation and campo.many_to_one:
            modelo_relacionado = campo.related_model

            for relacionado in modelo_relacionado._meta.get_fields():
                if (
                    getattr(relacionado, "concrete", False)
                    and relacionado.get_internal_type() in (
                        "CharField",
                        "TextField",
                        "EmailField",
                        "SlugField",
                        "URLField",
                    )
                ):
                    consulta |= Q(
                        **{
                            f"{nombre}__{relacionado.name}__icontains": termino
                        }
                    )

            if termino.isdigit():
                consulta |= Q(**{f"{nombre}_id": int(termino)})

    # Permite buscar fechas escritas como día/mes/año.
    for formato in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            fecha = datetime.strptime(termino, formato).date()
            for campo in modelo._meta.get_fields():
                if (
                    getattr(campo, "concrete", False)
                    and campo.get_internal_type() == "DateField"
                ):
                    consulta |= Q(**{campo.name: fecha})
            break
        except ValueError:
            continue

    return queryset.filter(consulta).distinct() if consulta else queryset
