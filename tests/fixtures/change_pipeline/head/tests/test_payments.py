import unittest
from payments.checkout import checkout, refund_order, total


class PaymentTests(unittest.TestCase):
    def test_checkout(self):
        self.assertEqual(checkout(100), 100)

    def test_refund(self):
        self.assertEqual(refund_order(100), 100)

    def test_total(self):
        self.assertEqual(total(100), 110)

    def test_zero_total(self):
        self.assertEqual(total(0), 0)
