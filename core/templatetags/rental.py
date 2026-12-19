from decimal import Decimal

from django import template

from core.exports import display

register = template.Library()
register.filter("report_value", display)


@register.filter
def number(value):
    return isinstance(value, (Decimal, int))
