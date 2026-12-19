import unittest
from payments.shipping import shipping_cost


class ShippingTests(unittest.TestCase):
    def test_shipping(self):
        self.assertEqual(shipping_cost(), 5)
