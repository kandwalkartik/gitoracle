from .gateway import CardGateway
from .fees import fee


def checkout(amount):
    gateway = CardGateway()
    return gateway.charge(amount)


def refund_order(amount):
    gateway = CardGateway()
    return gateway.refund(amount)


def total(amount):
    return amount + fee(amount)
