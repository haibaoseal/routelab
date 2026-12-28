import unittest
from tools.decision_equivalence import order_class


def var(j):
    return {"op":"var","name":f"f{j}"}


def const(j):
    return {"op":"const","val":j}


def op(name,a,b):
    return dict(op=name,a=a,b=b)


def key(x):
    return order_class(dict(num=var(1), den=x))[0]


class Quotient(unittest.TestCase):
    def test_preserves_common_multiplies_and_ties(self):
        x = op("add", var(0), {"op":"pos_part","a":var(2)})
        self.assertEqual(key(x), key(op("mul",x,var(5))))
        self.assertEqual(key(x), key(op("mul",var(3),x)))
        self.assertNotEqual(key(x), key(op("mul",var(0),x)))

    def test_shared_factor_under_positive_part(self):
        scaled = op("add", op("mul",const(2),var(0)),
                    {"op":"pos_part","a":op("mul",const(2),var(2))})
        self.assertEqual(key(scaled),key(op("add",{"op":"pos_part","a":var(2)},var(0))))

    def test_reject_clamp_or_units(self):
        cases = [var(2), var(6), op("add", var(0),var(5)), op("mul", var(3),op("mul",var(3),var(3)))]
        for ast in cases:
            with self.assertRaises(ValueError):
                key(ast)
        with self.assertRaises(ValueError):
            order_class({"num":var(0),"den":var(0)})
