"""Tests for generator/parser.py, generator/ir.py, emitters, and cli."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

_COMMS_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_COMMS_ROOT))
sys.path.insert(0, str(_COMMS_ROOT / "python"))

from generator import cli, emitters, ir, parser  # noqa: E402


def _base_network() -> dict:
    with open(_COMMS_ROOT / "schemas" / "rov.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _load_py_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class GeneratorTests(unittest.TestCase):
    def test_emitter_registry(self) -> None:
        self.assertEqual(sorted(emitters.EMITTERS), ["c", "dbc", "html", "python"])
        self.assertIs(emitters.EMITTERS["c"], emitters.CEmitter)
        self.assertIs(emitters.EMITTERS["python"], emitters.PythonEmitter)
        self.assertNotIn("unknown", emitters.EMITTERS)

    def test_default_network_valid(self) -> None:
        net = parser.load_network(_COMMS_ROOT / "schemas" / "rov.json")
        self.assertEqual(set(net.buses.keys()), {"TETHER", "INTERNALCAN", "SENSORCAN"})
        self.assertEqual(
            set(net.nodes.keys()),
            {"FRONTEND", "ROVCORE", "ESCBOARD", "POWERBOARD", "SENSORBOARD", "MANIPULATOR"},
        )
        self.assertEqual(
            net.gateway_routes("ROVCORE"),
            {
                "INTERNALCAN": {0x300: ("TETHER",)},
                "TETHER": {0x102: ("INTERNALCAN", "SENSORCAN")},
            },
        )
        self.assertEqual(net.buses["INTERNALCAN"].multicast_group, "")
        self.assertEqual(net.buses["INTERNALCAN"].port, 0)
        self.assertEqual(net.messages[0].name, "FRONTEND_LedControl")
        self.assertEqual(net.messages[0].msg_name, "LedControl")

    def test_cli_generate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rc = cli.main(
                [
                    "--schema", str(_COMMS_ROOT / "schemas" / "rov.json"),
                    "--target", "python",
                    "--out-dir", str(out),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((out / "eer_comms_frontend.py").is_file())
            self.assertTrue((out / "eer_comms_rovcore.py").is_file())
            self.assertTrue((out / "eer_comms_escboard.py").is_file())

    def test_invalid_node_and_bus_casing_rejected(self) -> None:
        for bad_node in ("nodea", "NODE_A", "NODE1"):
            data = {
                "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
                "nodes": [{"name": bad_node, "buses": ["BUS"]}, {"name": "NODEB", "buses": ["BUS"]}],
                "messages": [
                    {
                        "name": "M",
                        "tx_node": bad_node,
                        "buses": ["BUS"],
                        "id": 1,
                        "period_ms": 10,
                        "signals": [{"name": "s", "rx_nodes": ["NODEB"], "min": 0, "max": 1, "mia_ms": 100}],
                    }
                ],
            }
            with self.assertRaises(ir.SchemaError, msg=f"Should reject node {bad_node!r}"):
                parser.parse_network(data)

        # Lowercase, underscore, or digit in bus name rejected.
        for bad_bus_name in ("tether", "INTERNAL_CAN", "BUS1"):
            bad_bus = {
                "buses": [{"name": bad_bus_name, "transport": "can", "max_frame_bytes": 8}],
                "nodes": [{"name": "ECUA", "buses": [bad_bus_name]}, {"name": "ECUB", "buses": [bad_bus_name]}],
                "messages": [
                    {
                        "name": "M",
                        "tx_node": "ECUA",
                        "buses": [bad_bus_name],
                        "id": 1,
                        "period_ms": 10,
                        "signals": [{"name": "s", "rx_nodes": ["ECUB"], "min": 0, "max": 1, "mia_ms": 100}],
                    }
                ],
            }
            with self.assertRaises(ir.SchemaError, msg=f"Should reject bus {bad_bus_name!r}"):
                parser.parse_network(bad_bus)

        # Bus and node cannot share the same name.
        same_name = {
            "buses": [{"name": "TETHER", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "TETHER", "buses": ["TETHER"]}, {"name": "ECUB", "buses": ["TETHER"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "TETHER",
                    "buses": ["TETHER"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "s", "rx_nodes": ["ECUB"], "min": 0, "max": 1, "mia_ms": 100}],
                }
            ],
        }
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(same_name)

        # Duplicate bus or node names in lists rejected.
        dup_bus = _base_network()
        dup_bus["buses"].append({"name": "INTERNALCAN", "transport": "can", "max_frame_bytes": 8})
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(dup_bus)

        dup_node = _base_network()
        dup_node["nodes"].append({"name": "FRONTEND", "buses": ["TETHER"]})
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(dup_node)

    def test_same_short_message_name_on_two_nodes_allowed(self) -> None:
        data = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "ECUA", "buses": ["BUS"]}, {"name": "ECUB", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "Status",
                    "tx_node": "ECUA",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "s", "rx_nodes": ["ECUB"], "min": 0, "max": 1, "mia_ms": 100}],
                },
                {
                    "name": "Status",
                    "tx_node": "ECUB",
                    "buses": ["BUS"],
                    "id": 2,
                    "period_ms": 10,
                    "signals": [{"name": "s", "rx_nodes": ["ECUA"], "min": 0, "max": 1, "mia_ms": 100}],
                },
            ],
        }
        net = parser.parse_network(data)
        self.assertEqual([m.name for m in net.messages], ["ECUA_Status", "ECUB_Status"])
        self.assertTrue(emitters.CEmitter().emit_network(net))
        self.assertTrue(emitters.PythonEmitter().emit_network(net))

    def test_signal_and_message_name_collision_rejected(self) -> None:
        # Exact / case-insensitive collision caught by parser.
        data = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "ECUA", "buses": ["BUS"]}, {"name": "ECUB", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "Status",
                    "tx_node": "ECUA",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "status", "rx_nodes": ["ECUB"], "min": 0, "max": 1, "mia_ms": 100}],
                }
            ],
        }
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # Distinct identifiers (LedControl vs led_control) do not collide without CamelCase splitting.
        data2 = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "ECUA", "buses": ["BUS"]}, {"name": "ECUB", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "LedControl",
                    "tx_node": "ECUA",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "led_control", "rx_nodes": ["ECUB"], "min": 0, "max": 1, "mia_ms": 100}],
                }
            ],
        }
        net2 = parser.parse_network(data2)
        self.assertTrue(emitters.CEmitter().emit_network(net2))
        self.assertTrue(emitters.PythonEmitter().emit_network(net2))

    def test_decimal_exact_bit_width_no_over_allocation(self) -> None:
        data = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "s",
                            "rx_nodes": ["C"],
                            "min": 0.0,
                            "max": 0.15,
                            "resolution": 0.05,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        net = parser.parse_network(data)
        self.assertEqual(net.messages[0].signals[0].bits, 2)

    def test_non_integer_span_rounds_up_bits(self) -> None:
        data = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "s",
                            "rx_nodes": ["C"],
                            "min": 0.0,
                            "max": 31.6,
                            "resolution": 1.0,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        net = parser.parse_network(data)
        sig = net.messages[0].signals[0]
        self.assertEqual(sig.bits, 6)
        self.assertEqual(sig.raw_max, 32)

    def test_non_integer_default_discrete_inference_and_rejection(self) -> None:
        data = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "s",
                            "rx_nodes": ["C"],
                            "min": 0,
                            "max": 100,
                            "default": 50.5,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        net = parser.parse_network(data)
        self.assertFalse(net.messages[0].signals[0].discrete)

        data["messages"][0]["signals"][0]["discrete"] = True
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_multicast_fields_validation(self) -> None:
        # Nested UDP options work even when 'transport' is omitted (defaults to udp_multicast).
        default_transport = _base_network()
        del next(b for b in default_transport["buses"] if b["name"] == "TETHER")["transport"]
        net = parser.parse_network(default_transport)
        self.assertEqual(net.buses["TETHER"].transport, "udp_multicast")
        self.assertEqual(net.buses["TETHER"].multicast_group, "239.255.42.1")
        self.assertEqual(net.buses["TETHER"].port, 5000)

        # Missing or null options rejected on UDP buses.
        for mutate in (
            lambda b: b.pop("options"),
            lambda b: b.__setitem__("options", None),
        ):
            data = _base_network()
            mutate(next(b for b in data["buses"] if b["name"] == "TETHER"))
            with self.assertRaises(ir.SchemaError):
                parser.parse_network(data)

        # Missing required fields inside options rejected.
        for field in ("multicast_group", "port"):
            data = _base_network()
            del next(b for b in data["buses"] if b["name"] == "TETHER")["options"][field]
            with self.assertRaises(ir.SchemaError):
                parser.parse_network(data)

        # Invalid option values and unknown option keys rejected.
        for bad_opts in (
            {"multicast_group": "10.0.0.1", "port": 5000},
            {"multicast_group": "not-an-ip", "port": 5000},
            {"multicast_group": "239.255.42.1", "port": 0},
            {"multicast_group": "239.255.42.1", "port": 65536},
            {"multicast_group": "239.255.42.1", "port": True},
            {"multicast_group": "239.255.42.1", "port": "5000"},
            {"multicast_group": "239.255.42.1", "port": 5000, "ttl": 1},
        ):
            data = _base_network()
            next(b for b in data["buses"] if b["name"] == "TETHER")["options"] = bad_opts
            with self.assertRaises(ir.SchemaError, msg=f"Should reject options {bad_opts!r}"):
                parser.parse_network(data)

        # Legacy flat UDP keys rejected (both replacing options and alongside options).
        for legacy_bus in (
            {
                "name": "TETHER",
                "transport": "udp_multicast",
                "multicast_group": "239.255.42.1",
                "port": 5000,
                "max_frame_bytes": 64,
            },
            {
                "name": "TETHER",
                "transport": "udp_multicast",
                "multicast_group": "239.255.42.1",
                "max_frame_bytes": 64,
                "options": {"multicast_group": "239.255.42.1", "port": 5000},
            },
        ):
            data = _base_network()
            data["buses"][0] = legacy_bus
            with self.assertRaises(ir.SchemaError):
                parser.parse_network(data)

        # Options and legacy UDP fields disallowed on CAN and CAN FD buses.
        for transport in ("can", "can_fd"):
            for field, val in (
                ("options", {"multicast_group": "239.0.0.1", "port": 5000}),
                ("options", {}),
                ("multicast_group", "239.0.0.1"),
                ("port", 5000),
            ):
                data = _base_network()
                bus = next(b for b in data["buses"] if b["name"] == "INTERNALCAN")
                bus["transport"] = transport
                bus[field] = val
                with self.assertRaises(ir.SchemaError, msg=f"Should reject {field} on {transport}"):
                    parser.parse_network(data)

    def test_can_fd_flag_follows_bus_transport(self) -> None:
        # >8 byte message on udp_multicast only must NOT set CAN_FLAG_FD.
        udp_data = {
            "buses": [
                {
                    "name": "BUS",
                    "transport": "udp_multicast",
                    "max_frame_bytes": 64,
                    "options": {"multicast_group": "239.255.0.1", "port": 5000},
                }
            ],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {"name": "s1", "rx_nodes": ["C"], "min": 0, "max": (1 << 64) - 1, "mia_ms": 100},
                        {"name": "s2", "rx_nodes": ["C"], "min": 0, "max": 65535, "mia_ms": 100},
                    ],
                }
            ],
        }
        udp_net = parser.parse_network(udp_data)
        c_src = emitters.CEmitter().emit_node(udp_net, "A")["eer_comms_a.c"]
        py_src = emitters.PythonEmitter().emit_node(udp_net, "A")["eer_comms_a.py"]
        self.assertIn("out_frame->flags = 0u;", c_src)
        self.assertIn("flags=0)", py_src)

        # Message on can_fd bus MUST set CAN_FLAG_FD.
        fd_data = {
            "buses": [{"name": "BUS", "transport": "can_fd", "max_frame_bytes": 64}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {"name": "s1", "rx_nodes": ["C"], "min": 0, "max": (1 << 64) - 1, "mia_ms": 100},
                        {"name": "s2", "rx_nodes": ["C"], "min": 0, "max": 65535, "mia_ms": 100},
                    ],
                }
            ],
        }
        fd_net = parser.parse_network(fd_data)
        self.assertEqual(fd_net.messages[0].length_bytes, 12)
        c_fd = emitters.CEmitter().emit_node(fd_net, "A")["eer_comms_a.c"]
        py_fd = emitters.PythonEmitter().emit_node(fd_net, "A")["eer_comms_a.py"]
        self.assertIn("out_frame->flags = EER_CAN_FLAG_FD;", c_fd)
        self.assertIn("flags=CAN_FLAG_FD)", py_fd)

    def test_64bit_signal_at_offset_1_roundtrips_in_generated_python(self) -> None:
        data = {
            "buses": [
                {
                    "name": "BUS",
                    "transport": "udp_multicast",
                    "max_frame_bytes": 64,
                    "options": {"multicast_group": "239.255.0.1", "port": 5000},
                }
            ],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {"name": "flag", "rx_nodes": ["C"], "min": 0, "max": 1, "mia_ms": 100},
                        {"name": "big", "rx_nodes": ["C"], "min": 0, "max": (1 << 64) - 1, "mia_ms": 100},
                    ],
                }
            ],
        }
        net = parser.parse_network(data)
        self.assertEqual(net.messages[0].length_bytes, 12)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            py_em = emitters.PythonEmitter()
            emitters.Emitter.write_files(py_em.emit_network(net), out)
            mod_a = _load_py_module(out / "eer_comms_a.py", "_test_64bit_a")
            mod_c = _load_py_module(out / "eer_comms_c.py", "_test_64bit_c")

            na = mod_a.CommsNode()
            nc = mod_c.CommsNode()
            big_val = (1 << 64) - 5
            na.tx.A_flag = True
            na.tx.A_big = big_val
            frame = na.tx_frame(mod_a.TxMsg.A_M)
            self.assertEqual(frame.len, 12)
            self.assertTrue(nc.rx_frame(mod_c.Bus.BUS, frame, now_ms=10))
            self.assertTrue(nc.rx.A_flag)
            self.assertEqual(nc.rx.A_big, big_val)

    def test_single_3bus_hub_gateway_allowed(self) -> None:
        data = {
            "buses": [
                {"name": "BUSA", "transport": "can", "max_frame_bytes": 8},
                {"name": "BUSB", "transport": "can", "max_frame_bytes": 8},
                {"name": "BUSC", "transport": "can", "max_frame_bytes": 8},
            ],
            "nodes": [
                {"name": "HUB", "buses": ["BUSA", "BUSB", "BUSC"], "gateway": True},
                {"name": "NA", "buses": ["BUSA"]},
                {"name": "NB", "buses": ["BUSB"]},
                {"name": "NC", "buses": ["BUSC"]},
            ],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "NA",
                    "buses": ["BUSA", "BUSB", "BUSC"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "x", "rx_nodes": ["NB", "NC"], "min": 0, "max": 255, "mia_ms": 100}],
                }
            ],
        }
        net = parser.parse_network(data)
        self.assertEqual(net.gateway_routes("HUB"), {"BUSA": {1: ("BUSB", "BUSC")}})
        c_files = emitters.CEmitter().emit_node(net, "HUB")
        self.assertIn("eer_comms_gateway_mask", c_files["eer_comms_hub.h"])
        py_files = emitters.PythonEmitter().emit_node(net, "HUB")
        self.assertIn("def gateway_mask", py_files["eer_comms_hub.py"])

    def test_parallel_gateways_rejected(self) -> None:
        data = _base_network()
        data["nodes"].append({"name": "GWTWO", "buses": ["TETHER", "INTERNALCAN"], "gateway": True})
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_three_gateway_ring_rejected(self) -> None:
        data = {
            "buses": [
                {"name": "BUSA", "transport": "can", "max_frame_bytes": 8},
                {"name": "BUSB", "transport": "can", "max_frame_bytes": 8},
                {"name": "BUSC", "transport": "can", "max_frame_bytes": 8},
            ],
            "nodes": [
                {"name": "GA", "buses": ["BUSA", "BUSB"], "gateway": True},
                {"name": "GB", "buses": ["BUSB", "BUSC"], "gateway": True},
                {"name": "GC", "buses": ["BUSC", "BUSA"], "gateway": True},
            ],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "GA",
                    "buses": ["BUSB"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "x", "rx_nodes": ["GB"], "min": 0, "max": 255, "mia_ms": 100}],
                }
            ],
        }
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_two_hop_gateway_rejected(self) -> None:
        data = {
            "buses": [
                {"name": "BUSA", "transport": "can", "max_frame_bytes": 8},
                {"name": "BUSB", "transport": "can", "max_frame_bytes": 8},
                {"name": "BUSC", "transport": "can", "max_frame_bytes": 8},
            ],
            "nodes": [
                {"name": "GA", "buses": ["BUSA", "BUSB"], "gateway": True},
                {"name": "GB", "buses": ["BUSB", "BUSC"], "gateway": True},
                {"name": "SRC", "buses": ["BUSA"]},
                {"name": "DST", "buses": ["BUSC"]},
            ],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "SRC",
                    "buses": ["BUSA", "BUSB", "BUSC"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [{"name": "x", "rx_nodes": ["DST"], "min": 0, "max": 255, "mia_ms": 100}],
                }
            ],
        }
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_over_definition_and_invalid_fields_rejected(self) -> None:
        for bad_field in ("bits", "signed", "scale"):
            data = _base_network()
            data["messages"][0]["signals"][0][bad_field] = 8
            with self.assertRaises(ir.SchemaError, msg=f"Should reject {bad_field}"):
                parser.parse_network(data)

    def test_mia_must_exceed_period(self) -> None:
        data = _base_network()
        data["messages"][0]["signals"][0]["mia_ms"] = 500
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_keyword_identifier_rejected_per_emitter(self) -> None:
        # C/C++ keyword 'struct' is valid in parser & Python emitter, rejected by C emitter.
        data = _base_network()
        data["messages"][0]["signals"][0]["name"] = "struct"
        net = parser.parse_network(data)
        with self.assertRaises(ir.SchemaError):
            emitters.CEmitter().emit_node(net, "FRONTEND")
        self.assertTrue(emitters.PythonEmitter().emit_node(net, "FRONTEND"))

        # Python keyword 'def' is valid in parser & C emitter, rejected by Python emitter.
        data = _base_network()
        data["messages"][0]["signals"][0]["name"] = "def"
        net = parser.parse_network(data)
        with self.assertRaises(ir.SchemaError):
            emitters.PythonEmitter().emit_node(net, "FRONTEND")
        self.assertTrue(emitters.CEmitter().emit_node(net, "FRONTEND"))

    def test_bool_in_numeric_field_rejected(self) -> None:
        data = _base_network()
        data["messages"][0]["signals"][0]["max"] = True
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_gateway_with_single_bus_rejected(self) -> None:
        data = _base_network()
        next(n for n in data["nodes"] if n["name"] == "FRONTEND")["gateway"] = True
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_duplicate_bus_in_node_rejected(self) -> None:
        data = _base_network()
        next(n for n in data["nodes"] if n["name"] == "FRONTEND")["buses"] = ["TETHER", "TETHER"]
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_same_short_signal_name_on_two_nodes_allowed(self) -> None:
        data = _base_network()
        power_msg = next(m for m in data["messages"] if m["name"] == "PowerTelemetry")
        power_msg["signals"].append(
            {
                "name": "rpm",
                "rx_nodes": ["FRONTEND"],
                "min": 0,
                "max": 5000,
                "mia_ms": 500,
            }
        )
        net = parser.parse_network(data)
        rx_names = [s.name for s in net.rx_signals("FRONTEND")]
        self.assertIn("ESCBOARD_rpm", rx_names)
        self.assertIn("ROVCORE_rpm", rx_names)

    def test_identifier_and_c_sentinel_collisions_rejected(self) -> None:
        # Leading underscore rejected in parser (schema-level rule)
        data = _base_network()
        data["messages"][0]["signals"][0]["name"] = "_bad"
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # Bus named 'COUNT' -> EER_BUS_COUNT collision in C emitter (allowed in parser & Python)
        data = _base_network()
        data["buses"].append({"name": "COUNT", "transport": "can", "max_frame_bytes": 8})
        net = parser.parse_network(data)
        with self.assertRaises(ir.SchemaError):
            emitters.CEmitter().emit_network(net)
        self.assertTrue(emitters.PythonEmitter().emit_network(net))

        # Case-insensitive signal collision rejected in parser
        data = _base_network()
        data["messages"][0]["signals"].append(
            {
                "name": "LED_1_brightness",
                "rx_nodes": ["ROVCORE"],
                "min": 0,
                "max": 255,
                "mia_ms": 2000,
            }
        )
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # Case-insensitive message collision rejected in parser
        data = _base_network()
        data["messages"].append(
            {
                "name": "ledcontrol",
                "tx_node": "FRONTEND",
                "buses": ["TETHER"],
                "id": "0x199",
                "period_ms": 500,
                "signals": [
                    {
                        "name": "extra",
                        "rx_nodes": ["ROVCORE"],
                        "min": 0,
                        "max": 1,
                        "mia_ms": 2000,
                    }
                ],
            }
        )
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

    def test_discrete_overflow_and_high_offset_uint64(self) -> None:
        # Unpack overflow: min=0, max=2^64-1, res=2 -> raw_max=2^63 -> raw_max*2 = 2^64 > uint64.
        # Valid in parser & Python (arbitrary precision ints), rejected by C emitter.
        bad = {
            "buses": [
                {
                    "name": "BUS",
                    "transport": "udp_multicast",
                    "max_frame_bytes": 64,
                    "options": {"multicast_group": "239.255.0.1", "port": 5000},
                }
            ],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "big",
                            "rx_nodes": ["C"],
                            "min": 0,
                            "max": (1 << 64) - 1,
                            "resolution": 2,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        net = parser.parse_network(bad)
        with self.assertRaises(ir.SchemaError):
            emitters.CEmitter().emit_network(net)
        self.assertTrue(emitters.PythonEmitter().emit_network(net))

        # Valid uint64 with offset > INT64_MAX must emit UINT64_C (never INT64_C).
        good = {
            "buses": [
                {
                    "name": "BUS",
                    "transport": "udp_multicast",
                    "max_frame_bytes": 64,
                    "options": {"multicast_group": "239.255.0.1", "port": 5000},
                }
            ],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "hi",
                            "rx_nodes": ["C"],
                            "min": (1 << 63) + 10,
                            "max": (1 << 63) + 110,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        net = parser.parse_network(good)
        c_files = emitters.CEmitter().emit_node(net, "A")
        c_all = c_files["eer_comms_a.h"] + c_files["eer_comms_a.c"]
        self.assertIn(f"UINT64_C({(1 << 63) + 10})", c_all)
        self.assertNotRegex(c_all, r"\bINT64_C\(")

    def test_additional_negative_validations(self) -> None:
        # Self-RX (rx_node == tx_node)
        data = _base_network()
        data["messages"][0]["signals"][0]["rx_nodes"].append("FRONTEND")
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # offset > min
        data = _base_network()
        data["messages"][0]["signals"][0]["offset"] = 10
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # min >= max
        data = _base_network()
        data["messages"][0]["signals"][0]["min"] = 255
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # resolution <= 0
        data = _base_network()
        data["messages"][0]["signals"][0]["resolution"] = 0
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # Duplicate rx_nodes rejected
        data = _base_network()
        data["messages"][0]["signals"][0]["rx_nodes"].append("ROVCORE")
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # Invalid unit (non-string or newline) rejected
        for bad_unit in (123, "V\n#include <bad.h>"):
            data = _base_network()
            data["messages"][0]["signals"][0]["unit"] = bad_unit
            with self.assertRaises(ir.SchemaError):
                parser.parse_network(data)

        # Out-of-bounds start_bit rejected without giant shift
        data = _base_network()
        data["messages"][0]["signals"][0]["start_bit"] = 10**9
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(data)

        # Continuous resolution underflowing IEEE-754 double to 0.0 rejected by C & Python emitters
        tiny = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "t",
                            "rx_nodes": ["C"],
                            "min": 0.0,
                            "max": 1e-399,
                            "resolution": 1e-400,
                            "discrete": False,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        # Use Decimal directly since Python float literal 1e-400 is already 0.0.
        from decimal import Decimal
        tiny["messages"][0]["signals"][0]["max"] = Decimal("1e-399")
        tiny["messages"][0]["signals"][0]["resolution"] = Decimal("1e-400")
        tiny_net = parser.parse_network(tiny)
        with self.assertRaises(ir.SchemaError):
            emitters.CEmitter().emit_network(tiny_net)
        with self.assertRaises(ir.SchemaError):
            emitters.PythonEmitter().emit_network(tiny_net)

    def test_float_fallback_and_53bit_rounding(self) -> None:
        # Wide span (-2e38..2e38) exceeds FLT_MAX on (max - offset) -> must promote to double in C.
        wide = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "wide",
                            "rx_nodes": ["C"],
                            "min": -2e38,
                            "max": 2e38,
                            "resolution": 1e35,
                            "discrete": False,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        wide_net = parser.parse_network(wide)
        c_hdr = emitters.CEmitter().emit_node(wide_net, "A")["eer_comms_a.h"]
        self.assertIn("double A_wide;", c_hdr)

        # 53-bit continuous signal in Python must not round odd integers >= 2^52 up by 1.
        hi53 = {
            "buses": [{"name": "BUS", "transport": "can_fd", "max_frame_bytes": 64}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "p",
                            "rx_nodes": ["C"],
                            "min": 0.0,
                            "max": float((1 << 53) - 1),
                            "resolution": 1.0,
                            "discrete": False,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        hi53_net = parser.parse_network(hi53)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            emitters.Emitter.write_files(emitters.PythonEmitter().emit_network(hi53_net), out)
            mod_a = _load_py_module(out / "eer_comms_a.py", "_test_53bit_a")
            mod_c = _load_py_module(out / "eer_comms_c.py", "_test_53bit_c")
            na, nc = mod_a.CommsNode(), mod_c.CommsNode()
            odd_val = float((1 << 52) + 1)
            na.tx.A_p = odd_val
            frame = na.tx_frame(mod_a.TxMsg.A_M)
            self.assertTrue(nc.rx_frame(mod_c.Bus.BUS, frame, now_ms=10))
            self.assertEqual(nc.rx.A_p, odd_val)

    def test_e2e_seed_mismatch_and_validation(self) -> None:
        # Empty e2e, seed without checksum, or out-of-range seed rejected.
        for bad_e2e in (
            {},
            {"counter": False, "checksum": False},
            {"counter": True, "checksum_seed": 1},
            {"checksum": True, "checksum_seed": 256},
        ):
            data = _base_network()
            data["messages"][1]["e2e"] = bad_e2e
            with self.assertRaises(ir.SchemaError, msg=f"Should reject {bad_e2e!r}"):
                parser.parse_network(data)

        # Counter-only (4-bit header at bits 0..3) and checksum-only (default seed 0, 8-bit header at bits 0..7).
        ctr_only = _base_network()
        ctr_only["messages"][0]["e2e"] = {"counter": True}
        net_ctr = parser.parse_network(ctr_only)
        self.assertEqual(net_ctr.messages[0].signals[0].start_bit, 4)
        self.assertTrue(emitters.CEmitter().emit_network(net_ctr))
        self.assertTrue(emitters.PythonEmitter().emit_network(net_ctr))

        crc_only = _base_network()
        crc_only["messages"][0]["e2e"] = {"checksum": True}
        net_crc = parser.parse_network(crc_only)
        self.assertEqual(net_crc.messages[0].signals[0].start_bit, 8)
        self.assertEqual(net_crc.messages[0].checksum_seed, 0)
        self.assertTrue(emitters.CEmitter().emit_network(net_crc))
        self.assertTrue(emitters.PythonEmitter().emit_network(net_crc))

        # Bumping checksum_seed on receiver rejects frames packed with old seed.
        d1 = _base_network()
        d2 = _base_network()
        d2["messages"][1]["e2e"]["checksum_seed"] = "0xA6"
        net1 = parser.parse_network(d1)
        net2 = parser.parse_network(d2)
        with tempfile.TemporaryDirectory() as tmp:
            out1 = Path(tmp) / "v1"
            out2 = Path(tmp) / "v2"
            emitters.Emitter.write_files(emitters.PythonEmitter().emit_node(net1, "FRONTEND"), out1)
            emitters.Emitter.write_files(emitters.PythonEmitter().emit_node(net2, "ROVCORE"), out2)
            fe_v1 = _load_py_module(out1 / "eer_comms_frontend.py", "_test_e2e_fe_v1")
            rov_v2 = _load_py_module(out2 / "eer_comms_rovcore.py", "_test_e2e_rov_v2")
            frame = fe_v1.CommsNode().tx_frame(fe_v1.TxMsg.FRONTEND_PILOTINPUT)
            self.assertFalse(rov_v2.CommsNode().rx_frame(rov_v2.Bus.TETHER, frame, now_ms=100))

    def test_explicit_start_bit_and_length_bytes(self) -> None:
        # Explicit gapped start_bits + padded DLC=8 roundtrip cleanly.
        data = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "B", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "length_bytes": 8,
                    "signals": [
                        {"name": "s1", "rx_nodes": ["B"], "min": 0, "max": 255, "mia_ms": 100, "start_bit": 16},
                        {"name": "s2", "rx_nodes": ["B"], "min": 0, "max": 255, "mia_ms": 100, "start_bit": 40},
                    ],
                }
            ],
        }
        net = parser.parse_network(data)
        self.assertEqual(net.messages[0].length_bytes, 8)
        self.assertEqual([s.start_bit for s in net.messages[0].signals], [16, 40])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            emitters.Emitter.write_files(emitters.PythonEmitter().emit_network(net), out)
            mod_a = _load_py_module(out / "eer_comms_a.py", "_test_explicit_a")
            mod_b = _load_py_module(out / "eer_comms_b.py", "_test_explicit_b")
            na, nb = mod_a.CommsNode(), mod_b.CommsNode()
            na.tx.A_s1 = 0xAB
            na.tx.A_s2 = 0xCD
            frame = na.tx_frame(mod_a.TxMsg.A_M)
            self.assertEqual(frame.len, 8)
            self.assertEqual(frame.data, bytes([0, 0, 0xAB, 0, 0, 0xCD, 0, 0]))
            self.assertTrue(nb.rx_frame(mod_b.Bus.BUS, frame, now_ms=10))
            self.assertEqual(nb.rx.A_s1, 0xAB)
            self.assertEqual(nb.rx.A_s2, 0xCD)

        # Overlapping start_bit rejected.
        overlap = json.loads(json.dumps(data))
        overlap["messages"][0]["signals"][1]["start_bit"] = 20
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(overlap)

        # start_bit overlapping E2E header rejected.
        e2e_clash = json.loads(json.dumps(data))
        e2e_clash["messages"][0]["e2e"] = {"counter": True, "checksum": True}
        e2e_clash["messages"][0]["signals"][0]["start_bit"] = 8
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(e2e_clash)

        # length_bytes smaller than signals rejected.
        too_short = json.loads(json.dumps(data))
        too_short["messages"][0]["length_bytes"] = 5
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(too_short)

        # Non-DLC length_bytes (e.g. 9) rejected.
        bad_dlc = json.loads(json.dumps(data))
        bad_dlc["buses"][0] = {"name": "BUS", "transport": "can_fd", "max_frame_bytes": 64}
        bad_dlc["messages"][0]["length_bytes"] = 9
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(bad_dlc)

    def test_edge_cases_schema_and_validation_fixes(self) -> None:
        # 1. Duplicate (multicast_group, port) across two udp_multicast buses rejected.
        dup_mc = _base_network()
        dup_mc["buses"].append(
            {
                "name": "EXTRA",
                "transport": "udp_multicast",
                "max_frame_bytes": 64,
                "options": {
                    "multicast_group": "239.255.42.1",
                    "port": 5000,
                },
            }
        )
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(dup_mc)

        # 2. Continuous span (max - offset) overflowing double rejected by C & Python emitters.
        span_ovf = {
            "buses": [{"name": "BUS", "transport": "can", "max_frame_bytes": 8}],
            "nodes": [{"name": "A", "buses": ["BUS"]}, {"name": "C", "buses": ["BUS"]}],
            "messages": [
                {
                    "name": "M",
                    "tx_node": "A",
                    "buses": ["BUS"],
                    "id": 1,
                    "period_ms": 10,
                    "signals": [
                        {
                            "name": "s",
                            "rx_nodes": ["C"],
                            "min": -1e308,
                            "max": 1e308,
                            "resolution": 1e307,
                            "discrete": False,
                            "mia_ms": 100,
                        }
                    ],
                }
            ],
        }
        ovf_net = parser.parse_network(span_ovf)
        with self.assertRaises(ir.SchemaError):
            emitters.CEmitter().emit_network(ovf_net)
        with self.assertRaises(ir.SchemaError):
            emitters.PythonEmitter().emit_network(ovf_net)

        # 3. edge_cases.json: stepped (0..255, res=2 -> unpacked_max=256) must pick uint16_t in C,
        #    and full Python roundtrip covers bool, unaligned u64, INT64_MIN, double, res>1, E2E modes, and 3-bus fanout.
        net = parser.load_network(_COMMS_ROOT / "tests" / "edge_cases.json")
        c_hdr = emitters.CEmitter().emit_node(net, "EDGEALPHA")["eer_comms_edgealpha.h"]
        self.assertIn("uint16_t EDGEALPHA_stepped;", c_hdr)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            emitters.Emitter.write_files(emitters.PythonEmitter().emit_network(net), out)
            mod_a = _load_py_module(out / "eer_comms_edgealpha.py", "_test_edge_alpha")
            mod_h = _load_py_module(out / "eer_comms_edgehub.py", "_test_edge_hub")
            mod_s = _load_py_module(out / "eer_comms_edgesink.py", "_test_edge_sink")

            na, nh, ns = mod_a.CommsNode(), mod_h.CommsNode(), mod_s.CommsNode()
            na.tx.EDGEALPHA_flag = True
            na.tx.EDGEALPHA_unaligned_u64 = (1 << 64) - 5
            na.tx.EDGEALPHA_signed_i64 = -(1 << 63)
            na.tx.EDGEALPHA_fine_double = -123.45678
            na.tx.EDGEALPHA_stepped = 255
            na.tx.EDGEALPHA_offset_lt_min = 73
            na.tx.EDGEALPHA_arm_state = mod_a.ArmState.FAULT
            na.tx.EDGEALPHA_fault_code = mod_a.FaultCode.OVERTEMP

            frame = na.tx_frame(mod_a.TxMsg.EDGEALPHA_TYPES)
            self.assertTrue(nh.rx_frame(mod_h.Bus.FD, frame, now_ms=10))
            self.assertTrue(nh.rx.EDGEALPHA_flag)
            self.assertEqual(nh.rx.EDGEALPHA_unaligned_u64, (1 << 64) - 5)
            self.assertEqual(nh.rx.EDGEALPHA_signed_i64, -(1 << 63))
            self.assertAlmostEqual(nh.rx.EDGEALPHA_fine_double, -123.45678, places=5)
            self.assertEqual(nh.rx.EDGEALPHA_stepped, 256)
            self.assertEqual(nh.rx.EDGEALPHA_offset_lt_min, 75)
            self.assertIs(nh.rx.EDGEALPHA_arm_state, mod_h.ArmState.FAULT)
            self.assertIs(nh.rx.EDGEALPHA_fault_code, mod_h.FaultCode.OVERTEMP)

            # Invalid TX enum values (out-of-range, bool, float) fall back to signal default on pack.
            na.tx.EDGEALPHA_arm_state = 99  # type: ignore[assignment]
            na.tx.EDGEALPHA_fault_code = 7  # type: ignore[assignment]
            na.tx.EDGEALPHA_non_zero_mode = True  # type: ignore[assignment]
            frame_bad_tx = na.tx_frame(mod_a.TxMsg.EDGEALPHA_TYPES)
            self.assertTrue(nh.rx_frame(mod_h.Bus.FD, frame_bad_tx, now_ms=15))
            self.assertIs(nh.rx.EDGEALPHA_arm_state, mod_h.ArmState.DISARMED)
            self.assertIs(nh.rx.EDGEALPHA_fault_code, mod_h.FaultCode.OVERCURRENT)
            self.assertIs(nh.rx.EDGEALPHA_non_zero_mode, mod_h.NonZeroMode.START)

            na.tx.EDGEALPHA_arm_state = 1.0  # type: ignore[assignment]
            frame_float_tx = na.tx_frame(mod_a.TxMsg.EDGEALPHA_TYPES)
            self.assertTrue(nh.rx_frame(mod_h.Bus.FD, frame_float_tx, now_ms=16))
            self.assertIs(nh.rx.EDGEALPHA_arm_state, mod_h.ArmState.DISARMED)

            # Invalid wire enum value on RX falls back to signal default.
            nh.tx.EDGEHUB_hub_arm_state = mod_h.ArmState.FAULT
            f_chk = nh.tx_frame(mod_h.TxMsg.EDGEHUB_CHECKSUMONLY)
            raw_bytes = bytearray(f_chk.data)
            raw_bytes[2] = 3  # invalid 2-bit value for ArmState {0, 1, 2}
            from eer_comms.frame import CanFrame, crc8_sae_j1850
            raw_bytes[0] = crc8_sae_j1850(0, f_chk.can_id, raw_bytes[1:])
            bad_rx = CanFrame(can_id=f_chk.can_id, data=bytes(raw_bytes), flags=f_chk.flags)
            self.assertTrue(na.rx_frame(mod_a.Bus.FD, bad_rx, now_ms=18))
            self.assertIs(na.rx.EDGEHUB_hub_arm_state, mod_a.ArmState.ARMED)

            # Unused enums are not emitted on nodes that do not reference them.
            self.assertFalse(hasattr(mod_s, "ArmState"))
            self.assertFalse(hasattr(mod_s, "FaultCode"))

            # Multi-bus gateway fanout mask on EDGEHUB.
            self.assertEqual(
                nh.gateway_mask(mod_h.Bus.FD, mod_h.MSG_ID_EDGEALPHA_FANOUT),
                (1 << mod_h.Bus.BUSB) | (1 << mod_h.Bus.BUSC),
            )

            # RX-only EDGESINK unpacks Fanout with explicit start_bit=16 and length_bytes=8.
            na.tx.EDGEALPHA_val = 0xAB
            f_fan = na.tx_frame(mod_a.TxMsg.EDGEALPHA_FANOUT)
            self.assertEqual(f_fan.len, 8)
            self.assertTrue(ns.rx_frame(mod_s.Bus.BUSB, f_fan, now_ms=20))
            self.assertEqual(ns.rx.EDGEALPHA_val, 0xAB)

    def test_enum_validation_rules(self) -> None:
        # Single-member enum uses 1 bit and defaults to its only member.
        single = _base_network()
        single.setdefault("enums", []).append({"name": "OnlyOne", "values": {"ONLY": 0}})
        single["messages"][0]["signals"].append(
            {"name": "only_sig", "rx_nodes": ["ROVCORE"], "enum": "OnlyOne", "mia_ms": 2000}
        )
        net = parser.parse_network(single)
        sig = [s for s in net.tx_signals("FRONTEND") if s.signal_name == "only_sig"][0]
        self.assertEqual(sig.bits, 1)
        self.assertEqual(int(sig.default), 0)
        self.assertEqual(sig.enum_type, "OnlyOne")

        # Unknown enum rejected.
        bad = _base_network()
        bad["messages"][0]["signals"].append(
            {"name": "mode", "rx_nodes": ["ROVCORE"], "enum": "Missing", "mia_ms": 2000}
        )
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(bad)

        # Numeric fields alongside enum rejected.
        bad = _base_network()
        bad.setdefault("enums", []).append({"name": "Mode", "values": {"A": 0, "B": 1}})
        bad["messages"][0]["signals"].append(
            {"name": "mode", "rx_nodes": ["ROVCORE"], "enum": "Mode", "min": 0, "mia_ms": 2000}
        )
        with self.assertRaises(ir.SchemaError):
            parser.parse_network(bad)

        # Unknown default member or non-string default rejected.
        for bad_default in ("NOPE", 0):
            bad = _base_network()
            bad.setdefault("enums", []).append({"name": "Mode", "values": {"A": 0, "B": 1}})
            bad["messages"][0]["signals"].append(
                {
                    "name": "mode",
                    "rx_nodes": ["ROVCORE"],
                    "enum": "Mode",
                    "default": bad_default,
                    "mia_ms": 2000,
                }
            )
            with self.assertRaises(ir.SchemaError):
                parser.parse_network(bad)

        # Duplicate values, negative values, > INT32_MAX, and case-colliding members rejected.
        for bad_enums in (
            [{"name": "Mode", "values": {"A": 0, "B": 0}}],
            [{"name": "Mode", "values": {"A": -1, "B": 0}}],
            [{"name": "Mode", "values": {"A": 0, "B": (1 << 31)}}],
            [{"name": "Mode", "values": {"A": 0, "a": 1}}],
            [{"name": "Mode", "values": {"A": 0}}, {"name": "mode", "values": {"B": 1}}],
            [{"name": "Empty", "values": {}}],
        ):
            bad = _base_network()
            bad.setdefault("enums", []).extend(bad_enums)
            with self.assertRaises(ir.SchemaError):
                parser.parse_network(bad)

        # Reserved C/Python enum name and member collisions rejected by respective emitters.
        c_col = _base_network()
        c_col.setdefault("enums", []).append({"name": "Bus", "values": {"A": 0, "B": 1}})
        net_col = parser.parse_network(c_col)
        with self.assertRaises(ir.SchemaError):
            emitters.CEmitter().emit_network(net_col)
        with self.assertRaises(ir.SchemaError):
            emitters.PythonEmitter().emit_network(net_col)

        for c_bad_enum in (
            {"name": "Tx", "values": {"MSG_COUNT": 0}},
            {"name": "CAN_FLAG", "values": {"FD": 0}},
            {"name": "MSG_ID", "values": {"FRONTEND_LEDCONTROL": 0}},
            {"name": "SIG_MIN", "values": {"FRONTEND_LED_1_BRIGHTNESS": 0}},
        ):
            bad_c = _base_network()
            bad_c.setdefault("enums", []).append(c_bad_enum)
            with self.assertRaises(ir.SchemaError):
                emitters.CEmitter().emit_network(parser.parse_network(bad_c))

        for py_bad_enum in (
            {"name": "Mode", "values": {"mro": 0}},
            {"name": "Mode", "values": {"value": 0}},
            {"name": "math", "values": {"A": 0}},
            {"name": "int", "values": {"A": 0}},
            {"name": "MSG_ID_FRONTEND_LEDCONTROL", "values": {"A": 0}},
            {"name": "SIG_MIN_FRONTEND_LED_1_BRIGHTNESS", "values": {"A": 0}},
        ):
            bad_py = _base_network()
            bad_py.setdefault("enums", []).append(py_bad_enum)
            with self.assertRaises(ir.SchemaError):
                emitters.PythonEmitter().emit_network(parser.parse_network(bad_py))

    def test_dbc_emitter_per_bus_e2e_enums_and_fd(self) -> None:
        # 1. Production rov.json produces one DBC per bus (udp_multicast + can).
        rov_net = parser.load_network(_COMMS_ROOT / "schemas" / "rov.json")
        dbc_files = emitters.DbcEmitter().emit_network(rov_net)
        self.assertEqual(sorted(dbc_files.keys()), ["internalcan.dbc", "sensorcan.dbc", "tether.dbc"])

        tether = dbc_files["tether.dbc"]
        self.assertIn("BU_: FRONTEND ROVCORE", tether)
        self.assertIn("BO_ 256 FRONTEND_LedControl: 2 FRONTEND", tether)
        self.assertIn('SG_ FRONTEND_led_1_brightness : 0|8@1+ (1,0) [0|255] "" ROVCORE', tether)
        self.assertIn("BO_ 257 FRONTEND_PilotInput: 12 FRONTEND", tether)
        self.assertIn('SG_ FRONTEND_PilotInput_checksum : 0|8@1+ (1,0) [0|255] "" ROVCORE', tether)
        self.assertIn('SG_ FRONTEND_PilotInput_counter : 8|4@1+ (1,0) [0|15] "" ROVCORE', tether)
        self.assertIn('SG_ FRONTEND_pilot_surge : 12|12@1+ (0.0005,-1) [-1|1] "" ROVCORE', tether)
        self.assertIn('BA_ "BusType" "CAN FD";', tether)
        self.assertIn('BA_ "GenMsgCycleTime" BO_ 257 20;', tether)
        self.assertIn('BA_ "VFrameFormat" BO_ 257 14;', tether)

        internal = dbc_files["internalcan.dbc"]
        self.assertIn('BA_ "BusType" "CAN";', internal)
        self.assertNotIn('BA_ "VFrameFormat" BO_', internal)
        self.assertIn("BO_ 768 ESCBOARD_EscTelemetry: 2 ESCBOARD", internal)
        self.assertIn('SG_ ESCBOARD_rpm : 0|15@1+ (1,-10000) [-10000|10000] "rpm" ROVCORE,FRONTEND', internal)

        # 2. edge_cases.json emits VAL_ tables for enums and handles counter-only/checksum-only E2E.
        edge_net = parser.load_network(_COMMS_ROOT / "tests" / "edge_cases.json")
        edge_dbcs = emitters.DbcEmitter().emit_network(edge_net)
        self.assertEqual(sorted(edge_dbcs.keys()), ["busb.dbc", "busc.dbc", "fd.dbc"])

        fd = edge_dbcs["fd.dbc"]
        self.assertIn('SG_ EDGEALPHA_Types_counter : 0|4@1+ (1,0) [0|15] "" EDGEHUB', fd)
        self.assertIn('SG_ EDGEALPHA_fine_double : 133|28@1+ (0.00001,-1000) [-1000|1000] "" EDGEHUB', fd)
        self.assertIn('VAL_ 256 EDGEALPHA_arm_state 0 "DISARMED" 1 "ARMED" 2 "FAULT" ;', fd)
        self.assertIn('VAL_ 256 EDGEALPHA_fault_code 0 "NONE" 2 "OVERCURRENT" 10 "OVERTEMP" ;', fd)
        self.assertIn('VAL_ 256 EDGEALPHA_non_zero_mode 1 "START" 2 "STOP" ;', fd)
        self.assertIn('VAL_ 512 EDGEHUB_hub_arm_state 0 "DISARMED" 1 "ARMED" 2 "FAULT" ;', fd)

        # 3. Deterministic output, DBC period_ms bound validation, and CLI integration.
        self.assertEqual(dbc_files, emitters.DbcEmitter().emit_network(rov_net))
        bad_period = _base_network()
        bad_period["messages"][0]["period_ms"] = (1 << 31)
        bad_period["messages"][0]["signals"][0]["mia_ms"] = (1 << 31) + 1
        bad_period["messages"][0]["signals"][1]["mia_ms"] = (1 << 31) + 1
        with self.assertRaises(ir.SchemaError):
            emitters.DbcEmitter().emit_network(parser.parse_network(bad_period))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rc = cli.main(["--schema", str(_COMMS_ROOT / "schemas" / "rov.json"), "--target", "dbc", "--out-dir", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual((out / "tether.dbc").read_text(encoding="utf-8"), tether)
            self.assertEqual((out / "internalcan.dbc").read_text(encoding="utf-8"), internal)

    def test_html_emitter_bundle_and_bit_grid(self) -> None:
        from generator.emitters.html import build_bit_grid

        rov_net = parser.load_network(_COMMS_ROOT / "schemas" / "rov.json")
        html_files = emitters.HtmlEmitter().emit_network(rov_net)

        expected_paths = {
            "style.css",
            "index.html",
            "enums.html",
            "buses/tether.html",
            "buses/internalcan.html",
            "buses/sensorcan.html",
            "nodes/frontend.html",
            "nodes/rovcore.html",
            "nodes/escboard.html",
            "nodes/powerboard.html",
            "nodes/sensorboard.html",
            "nodes/manipulator.html",
            "messages/frontend_ledcontrol.html",
            "messages/frontend_pilotinput.html",
            "messages/frontend_vehiclecommand.html",
            "messages/rovcore_powertelemetry.html",
            "messages/rovcore_systemstatus.html",
            "messages/escboard_esctelemetry.html",
            "messages/escboard_escdebug.html",
        }
        self.assertEqual(set(html_files.keys()), expected_paths)

        # Every byte row in every message must sum to exactly 8 bit columns.
        for msg in rov_net.messages:
            rows = build_bit_grid(msg)
            self.assertEqual(len(rows), msg.length_bytes)
            for row in rows:
                self.assertEqual(sum(c.colspan for c in row.cells), 8)

        # PilotInput bit layout: Byte 0 = FRONTEND_PilotInput_checksum [7:0], Byte 1 = pilot_surge [3:0] + FRONTEND_PilotInput_counter [3:0].
        pilot_html = html_files["messages/frontend_pilotinput.html"]
        self.assertIn("bootstrap@5.3.3/dist/css/bootstrap.min.css", pilot_html)
        self.assertIn('colspan="8" data-sig="sig-FRONTEND_PilotInput_checksum" class="bit-cell-signal bit-cell-e2e-crc"', pilot_html)
        self.assertIn('colspan="4" data-sig="sig-FRONTEND_PilotInput_counter" class="bit-cell-signal bit-cell-e2e-ctr"', pilot_html)
        self.assertIn('id="sig-FRONTEND_PilotInput_checksum"', pilot_html)
        self.assertIn('id="sig-FRONTEND_PilotInput_counter"', pilot_html)
        self.assertIn("pilot_surge", pilot_html)
        self.assertIn("[3:0]", pilot_html)
        self.assertIn("[11:4]", pilot_html)
        self.assertIn("CRC-8 (0xA5) + 4-bit Counter", pilot_html)

        # Gateway routing table rendered on ROVCORE node page, and bipartite SVG on gatewayed message.
        rovcore_html = html_files["nodes/rovcore.html"]
        self.assertIn("Gateway Routing Table", rovcore_html)
        self.assertIn("ESCBOARD_EscTelemetry", rovcore_html)
        esc_telem_html = html_files["messages/escboard_esctelemetry.html"]
        self.assertIn('class="routing-svg"', esc_telem_html)
        self.assertIn("GW / RX", esc_telem_html)
        self.assertIn("INTERNALCAN", esc_telem_html)
        self.assertIn("TETHER", esc_telem_html)

        # Edge cases schema: enums page lists ArmState/FaultCode/NonZeroMode and links back to signals.
        edge_net = parser.load_network(_COMMS_ROOT / "tests" / "edge_cases.json")
        edge_html = emitters.HtmlEmitter().emit_network(edge_net)
        self.assertIn('id="enum-ArmState"', edge_html["enums.html"])
        self.assertIn("OVERCURRENT", edge_html["enums.html"])
        self.assertIn("EDGEALPHA_arm_state", edge_html["enums.html"])
        self.assertIn('href="../enums.html#enum-ArmState"', edge_html["messages/edgealpha_types.html"])

        # Deterministic output and CLI integration.
        self.assertEqual(html_files, emitters.HtmlEmitter().emit_network(rov_net))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rc = cli.main(["--schema", str(_COMMS_ROOT / "schemas" / "rov.json"), "--target", "html", "--out-dir", str(out)])
            self.assertEqual(rc, 0)
            self.assertTrue((out / "index.html").is_file())
            self.assertTrue((out / "messages" / "frontend_pilotinput.html").is_file())


if __name__ == "__main__":
    unittest.main()
