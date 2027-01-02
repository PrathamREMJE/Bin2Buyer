from django import template

from number_formatting import format_inr, format_quantity


register = template.Library()


@register.filter
def quantity(value):
    """Show up to the stored 3 quantity decimals without trailing zeroes."""
    return format_quantity(value)


@register.filter
def inr(value):
    """Format a monetary Decimal with Indian digit grouping and two decimals."""
    return format_inr(value)
