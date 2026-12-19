class Gateway:
    def charge(self, amount):
        return amount

    def refund(self, amount):
        return amount


class CardGateway(Gateway):
    pass
