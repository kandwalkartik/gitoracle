class Gateway:
    def charge(self, amount, *, currency):
        return amount

    def reimburse(self, amount):
        return amount


class CardGateway(Gateway):
    pass
