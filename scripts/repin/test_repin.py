"""Synthetic tests only. No Altium or PCB files required."""
import unittest
from altium_repin import bank_plan, check_snapshot, check_schematic


def example():
    # Two GPIOs face two receivers in reverse order.
    pads = []
    connected = {}
    for part, x in (("U1", 0), ("U2", 30)):
        for pin, signal in enumerate(("DATA_A", "DATA_B"), 1):
            y = (pin if part == "U1" else 3 - pin) * 100
            key = f"{part}.{pin}"
            pads.append(dict(Component=part, Name=str(pin), X=x, Y=y, Layer="TopLayer",
                             Net=signal, UniqueID=part+"_"+str(pin)))
            pad = dict(kind="pad", layer="TopLayer", net=signal,
                       left=x-5, bottom=y-5, right=x+5, top=y+5)
            connected[key] = dict(pads=1, nets=[signal], objects=[pad])
    return dict(board="demo.PcbDoc", length_units="mil", pads=pads, copper=[],
                connected=connected, drivers=["U1.1", "U1.2"],
                targets={"DATA_A": "U2.1", "DATA_B": "U2.2"})


class TestRepin(unittest.TestCase):
    def test_assignment_and_readback(self):
        plan = bank_plan(example())
        self.assertEqual(plan["review"], [])
        self.assertEqual([o["new_net"] for o in plan["operations"]], ["DATA_B", "DATA_A"])
        capture = {"active": {"file_path": "demo.PcbDoc"}, "readback": {"items": [
            {"objects": [{"Net": o["new_net"]}]} for o in plan["operations"]]}}
        check_snapshot(plan, capture, "new_net")
        with self.assertRaises(ValueError):
            check_snapshot(plan, capture, "old_net")
        capture["schematic"] = {"components": []}
        with self.assertRaises(ValueError):
            check_schematic(plan, capture)

    def test_unrelated_branch(self):
        m = example()
        m["connected"]["U1.1"]["pads"] = 2
        with self.assertRaises(ValueError):
            bank_plan(m)

    def test_not_a_spare(self):
        m = example()
        m["spare"] = ["U2.1"]
        with self.assertRaises(ValueError):
            bank_plan(m)

    def test_already_ordered(self):
        m = example()
        for p in m["pads"][2:]:
            p["Y"] = 300 - p["Y"]
            obj = m["connected"]["U2."+p["Name"]]["objects"][0]
            obj.update(bottom=p["Y"]-5, top=p["Y"]+5)
        self.assertFalse(bank_plan(m)["operations"])

    def test_far_away_needs_review(self):
        m = example()
        for p in m["pads"][2:]:
            p["X"] = 200
            m["connected"]["U2."+p["Name"]]["objects"][0].update(left=195, right=205)
        self.assertTrue(bank_plan(m)["review"])
