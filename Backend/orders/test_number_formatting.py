from decimal import Decimal

from django.template import Context, Template
from django.test import SimpleTestCase

from .services import validate_requested_quantity


class NumberFormattingTests(SimpleTestCase):
    def test_quantity_format_preserves_meaningful_precision(self):
        template = Template("{{ whole|quantity }}|{{ half|quantity }}|{{ quarter|quantity }}")
        rendered = template.render(Context({
            "whole": Decimal("10.000"),
            "half": Decimal("10.500"),
            "quarter": Decimal("10.250"),
        }))
        self.assertEqual(rendered, "10|10.5|10.25")

    def test_currency_format_uses_two_decimals_and_indian_grouping(self):
        template = Template("{{ whole|inr }}|{{ half|inr }}|{{ large|inr }}|{{ rounded|inr }}")
        rendered = template.render(Context({
            "whole": Decimal("10"),
            "half": Decimal("10.5"),
            "large": Decimal("1500"),
            "rounded": Decimal("250.567"),
        }))
        self.assertEqual(rendered, "₹10.00|₹10.50|₹1,500.00|₹250.57")

    def test_exact_and_fractional_request_quantities_remain_exact_decimals(self):
        self.assertEqual(validate_requested_quantity("10"), Decimal("10.000"))
        self.assertEqual(validate_requested_quantity("10.5"), Decimal("10.500"))
        self.assertEqual(validate_requested_quantity("10.25"), Decimal("10.250"))
