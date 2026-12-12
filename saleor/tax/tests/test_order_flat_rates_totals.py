"""Hand-computed order totals for flat rate taxes.

Every expected amount below was worked out by hand from the inputs of the row, using
the currency precision (USD: 2, JPY: 0, KWD: 3 decimal places) and half-up rounding.
Line prices are given as `(undiscounted base unit price, base unit price, quantity)`;
a base unit price lower than the undiscounted one stands for a line level discount,
like a catalogue promotion or a specific product voucher.
"""

from decimal import Decimal

import pytest
from prices import Money, TaxedMoney

from ...core.taxes import zero_money
from ...discount import DiscountType, DiscountValueType, VoucherType
from ...discount.models import NotApplicable, Voucher, VoucherChannelListing
from ...order import OrderStatus
from ...order.base_calculations import calculate_prices
from ...order.models import Order, OrderLine
from .. import TaxCalculationStrategy
from ..calculations.order import update_order_prices_with_flat_rates
from ..models import TaxClassCountryRate


def _taxed(net, gross, currency):
    return TaxedMoney(net=Money(net, currency), gross=Money(gross, currency))


def _create_order(channel, tax_rate, prices_entered_with_tax, lines, shipping, variant):
    tax_configuration = channel.tax_configuration
    tax_configuration.country_exceptions.all().delete()
    tax_configuration.prices_entered_with_tax = prices_entered_with_tax
    tax_configuration.tax_calculation_strategy = TaxCalculationStrategy.FLAT_RATES
    tax_configuration.use_weighted_tax_for_shipping = False
    tax_configuration.save()
    TaxClassCountryRate.objects.create(
        country=channel.default_country, tax_class=None, rate=Decimal(tax_rate)
    )

    currency = channel.currency_code
    undiscounted_shipping, shipping_after_voucher = shipping
    order = Order.objects.create(
        channel=channel,
        currency=currency,
        status=OrderStatus.UNCONFIRMED,
        lines_count=len(lines),
        undiscounted_base_shipping_price_amount=Decimal(undiscounted_shipping),
        base_shipping_price_amount=Decimal(shipping_after_voucher),
        shipping_price_net_amount=Decimal(shipping_after_voucher),
        shipping_price_gross_amount=Decimal(shipping_after_voucher),
    )
    order_lines = OrderLine.objects.bulk_create(
        [
            OrderLine(
                order=order,
                product_name=str(variant.product),
                variant_name=str(variant),
                product_sku=variant.sku,
                is_shipping_required=True,
                is_gift_card=False,
                quantity=quantity,
                variant=variant,
                currency=currency,
                base_unit_price_amount=Decimal(base_unit_price),
                undiscounted_base_unit_price_amount=Decimal(undiscounted_unit_price),
                unit_price_net_amount=Decimal(base_unit_price),
                unit_price_gross_amount=Decimal(base_unit_price),
                undiscounted_unit_price_net_amount=Decimal(undiscounted_unit_price),
                undiscounted_unit_price_gross_amount=Decimal(undiscounted_unit_price),
                total_price_net_amount=Decimal(base_unit_price) * quantity,
                total_price_gross_amount=Decimal(base_unit_price) * quantity,
                undiscounted_total_price_net_amount=Decimal(undiscounted_unit_price)
                * quantity,
                undiscounted_total_price_gross_amount=Decimal(undiscounted_unit_price)
                * quantity,
                tax_rate=Decimal(0),
            )
            for undiscounted_unit_price, base_unit_price, quantity in lines
        ]
    )
    return order, order_lines


def _add_order_discount(order, discount_type, value_type, value):
    voucher = None
    if discount_type == DiscountType.VOUCHER:
        voucher = Voucher.objects.create(
            type=VoucherType.ENTIRE_ORDER,
            discount_value_type=value_type,
            apply_once_per_order=False,
        )
    order.discounts.create(
        type=discount_type,
        value_type=value_type,
        value=Decimal(value),
        name="Order discount",
        currency=order.currency,
        voucher=voucher,
    )


@pytest.mark.parametrize(
    (
        "_case",
        "channel_fixture",
        "tax_rate",
        "prices_entered_with_tax",
        "lines",
        "shipping",
        "order_discount",
        "expected_lines",
        "expected_subtotal",
        "expected_shipping",
        "expected_total",
        "expected_undiscounted_total",
        "expected_order_discount",
    ),
    [
        (
            "net prices, no discounts",
            "channel_USD",
            23,
            False,
            [("10.00", "10.00", 3), ("20.00", "20.00", 2)],
            ("10.00", "10.00"),
            None,
            [("30.00", "36.90"), ("40.00", "49.20")],
            ("70.00", "86.10"),
            ("10.00", "12.30"),
            ("80.00", "98.40"),
            ("80.00", "98.40"),
            "0.00",
        ),
        (
            "gross prices, no discounts",
            "channel_USD",
            23,
            True,
            [("10.00", "10.00", 3), ("20.00", "20.00", 2)],
            ("10.00", "10.00"),
            None,
            [("24.39", "30.00"), ("32.52", "40.00")],
            ("56.91", "70.00"),
            ("8.13", "10.00"),
            ("65.04", "80.00"),
            ("65.04", "80.00"),
            "0.00",
        ),
        (
            "net prices, 10% order promotion split across lines",
            "channel_USD",
            23,
            False,
            [("10.00", "10.00", 3), ("20.00", "20.00", 2)],
            ("10.00", "10.00"),
            (DiscountType.ORDER_PROMOTION, DiscountValueType.PERCENTAGE, "10"),
            [("27.00", "33.21"), ("36.00", "44.28")],
            ("63.00", "77.49"),
            ("10.00", "12.30"),
            ("73.00", "89.79"),
            ("80.00", "98.40"),
            "7.00",
        ),
        (
            "gross prices, fixed entire order voucher, odd cent goes to last line",
            "channel_USD",
            23,
            True,
            [("10.00", "10.00", 3), ("20.00", "20.00", 2)],
            ("10.00", "10.00"),
            (DiscountType.VOUCHER, DiscountValueType.FIXED, "10.00"),
            [("20.90", "25.71"), ("27.88", "34.29")],
            ("48.78", "60.00"),
            ("8.13", "10.00"),
            ("56.91", "70.00"),
            ("65.04", "80.00"),
            "10.00",
        ),
        (
            "net prices, fixed manual discount split between lines and shipping",
            "channel_USD",
            20,
            False,
            [("10.00", "10.00", 1)],
            ("5.00", "5.00"),
            (DiscountType.MANUAL, DiscountValueType.FIXED, "1.00"),
            [("9.33", "11.20")],
            ("9.33", "11.20"),
            ("4.67", "5.60"),
            ("14.00", "16.80"),
            ("15.00", "18.00"),
            "1.00",
        ),
        (
            "gross prices, line level discount and free shipping voucher",
            "channel_USD",
            20,
            True,
            [("50.00", "40.00", 2), ("9.99", "9.99", 1)],
            ("8.00", "0.00"),
            None,
            [("66.67", "80.00"), ("8.33", "9.99")],
            ("75.00", "89.99"),
            ("0.00", "0.00"),
            ("75.00", "89.99"),
            ("98.33", "117.99"),
            "0.00",
        ),
        (
            "zero decimal currency, gross prices, fixed order promotion",
            "channel_JPY",
            10,
            True,
            [("1000", "1000", 1), ("333", "333", 3)],
            ("500", "500"),
            (DiscountType.ORDER_PROMOTION, DiscountValueType.FIXED, "100"),
            [("864", "950"), ("863", "949")],
            ("1727", "1899"),
            ("455", "500"),
            ("2182", "2399"),
            ("2272", "2499"),
            "100",
        ),
        (
            "three decimal currency, net prices, 10% order promotion",
            "channel_KWD",
            5,
            False,
            [("1.250", "1.250", 3), ("0.333", "0.333", 2)],
            ("0.500", "0.500"),
            (DiscountType.ORDER_PROMOTION, DiscountValueType.PERCENTAGE, "10"),
            [("3.375", "3.544"), ("0.599", "0.629")],
            ("3.974", "4.173"),
            ("0.500", "0.525"),
            ("4.474", "4.698"),
            ("4.916", "5.162"),
            "0.442",
        ),
    ],
)
def test_order_totals(
    _case,
    channel_fixture,
    tax_rate,
    prices_entered_with_tax,
    lines,
    shipping,
    order_discount,
    expected_lines,
    expected_subtotal,
    expected_shipping,
    expected_total,
    expected_undiscounted_total,
    expected_order_discount,
    request,
    product,
):
    # given
    channel = request.getfixturevalue(channel_fixture)
    currency = channel.currency_code
    variant = product.variants.first()
    order, order_lines = _create_order(
        channel, tax_rate, prices_entered_with_tax, lines, shipping, variant
    )
    if order_discount:
        _add_order_discount(order, *order_discount)

    # when
    calculate_prices(order, order_lines)
    update_order_prices_with_flat_rates(order, order_lines, prices_entered_with_tax)

    # then
    assert [line.total_price for line in order_lines] == [
        _taxed(net, gross, currency) for net, gross in expected_lines
    ]
    assert order.subtotal == _taxed(*expected_subtotal, currency)
    assert order.shipping_price == _taxed(*expected_shipping, currency)
    assert order.total == _taxed(*expected_total, currency)
    assert order.undiscounted_total == _taxed(*expected_undiscounted_total, currency)
    order_discounts_amount = sum(
        (discount.amount for discount in order.discounts.all()), zero_money(currency)
    )
    assert order_discounts_amount == Money(expected_order_discount, currency)

    # the lines add up to the subtotal and the subtotal and shipping to the total
    lines_total = sum(
        (line.total_price for line in order_lines), _taxed(0, 0, currency)
    )
    assert lines_total == order.subtotal
    assert order.subtotal + order.shipping_price == order.total

    # the order level discount is exactly the difference between the prices before
    # and after it, on the side the prices were entered with
    entered = "gross" if prices_entered_with_tax else "net"
    base_total = order.base_shipping_price + sum(
        (line.base_unit_price * line.quantity for line in order_lines),
        zero_money(currency),
    )
    assert base_total - getattr(order.total, entered) == order_discounts_amount


@pytest.mark.parametrize(
    ("_case", "channel_fixture", "min_spent", "value", "expected_error"),
    [
        (
            "zero decimal currency, one yen short",
            "channel_JPY",
            "1000",
            "999",
            "This offer is only valid for orders over 1000 JPY.",
        ),
        (
            "three decimal currency, one fils short",
            "channel_KWD",
            "10.000",
            "9.999",
            "This offer is only valid for orders over 10.000 KWD.",
        ),
    ],
)
def test_voucher_min_spent_rejects_value_below_threshold(
    _case, channel_fixture, min_spent, value, expected_error, request
):
    # given
    channel = request.getfixturevalue(channel_fixture)
    currency = channel.currency_code
    voucher = Voucher.objects.create(type=VoucherType.ENTIRE_ORDER)
    VoucherChannelListing.objects.create(
        voucher=voucher,
        channel=channel,
        discount=Money(1, currency),
        min_spent=Money(Decimal(min_spent), currency),
    )

    # when
    with pytest.raises(NotApplicable) as error:
        voucher.validate_min_spent(Money(Decimal(value), currency), channel)

    # then
    assert str(error.value) == expected_error
    assert error.value.min_spent == Money(Decimal(min_spent), currency)


@pytest.mark.parametrize(
    ("_case", "channel_fixture", "min_spent"),
    [
        ("zero decimal currency", "channel_JPY", "1000"),
        ("three decimal currency", "channel_KWD", "10.000"),
    ],
)
def test_voucher_min_spent_accepts_value_equal_to_threshold(
    _case, channel_fixture, min_spent, request
):
    # given
    channel = request.getfixturevalue(channel_fixture)
    currency = channel.currency_code
    voucher = Voucher.objects.create(type=VoucherType.ENTIRE_ORDER)
    VoucherChannelListing.objects.create(
        voucher=voucher,
        channel=channel,
        discount=Money(1, currency),
        min_spent=Money(Decimal(min_spent), currency),
    )

    # when
    result = voucher.validate_min_spent(Money(Decimal(min_spent), currency), channel)

    # then
    assert result is None
