#!/usr/bin/python

import unittest
import ast
import copy
import os
import gzip
import sys
import subprocess
import collections
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

# simple magic for using scripts within a source tree
basedir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(os.path.join(basedir, 'cartconf')):
    sys.path.append(basedir)

from cartconf import parser


testdir = os.path.dirname(__file__)
testdatadir = os.path.join(testdir, 'data')


class LabelTest(unittest.TestCase):

    def test_initialization(self):
        label = parser.Label("test")
        self.assertEqual(label.name, "test")
        self.assertIsNone(label.var_name)
        self.assertEqual(label.long_name, "test")
        self.assertIsNotNone(label.hash_val)
        self.assertIsNone(label.hash_var)

        label_with_var = parser.Label("test", "var")
        self.assertEqual(label_with_var.name, "var")
        self.assertEqual(label_with_var.var_name, "test")
        self.assertEqual(label_with_var.long_name, "(test=var)")
        self.assertIsNotNone(label_with_var.hash_val)
        self.assertIsNotNone(label_with_var.hash_var)

    def test_str(self):
        label = parser.Label("test")
        self.assertEqual(str(label), "test")

        label_with_var = parser.Label("test", "var")
        self.assertEqual(str(label_with_var), "(test=var)")

    def test_repr(self):
        label = parser.Label("test")
        self.assertEqual(repr(label), "test")

        label_with_var = parser.Label("test", "var")
        self.assertEqual(repr(label_with_var), "(test=var)")

    def test_eq(self):
        label1 = parser.Label("test")
        label2 = parser.Label("test")
        label3 = parser.Label("test", "var")
        label4 = parser.Label("test", "var")

        self.assertTrue(label1 == label2)
        self.assertFalse(label1 == label3)
        self.assertFalse(label4 == label1)
        self.assertTrue(label3 == label4)

    def test_ne(self):
        label1 = parser.Label("test")
        label2 = parser.Label("test")
        label3 = parser.Label("test", "var")
        label4 = parser.Label("test", "var")

        self.assertFalse(label1 != label2)
        self.assertTrue(label1 != label3)
        self.assertTrue(label4 != label1)
        self.assertFalse(label3 != label4)

    def test_hash(self):
        label1 = parser.Label("test")
        label2 = parser.Label("test")
        label3 = parser.Label("test", "var")
        label4 = parser.Label("test", "var")

        self.assertEqual(hash(label1), label1.hash_internal(label1.name))
        self.assertEqual(hash(label1), label1.hash_val)
        self.assertEqual(hash(label3), label3.hash_internal(label3.name))
        self.assertEqual(hash(label3), label3.hash_val)
        self.assertIsNone(label1.hash_var)
        self.assertEqual(label3.hash_var, label3.hash_internal(label3.long_name))

        hash_name = label1.hash_internal

        self.assertEqual(hash_name(label1.name), hash_name(label2.name))
        self.assertEqual(hash_name(label1.long_name), hash_name(label2.long_name))
        self.assertNotEqual(hash_name(label1.name), hash_name(label3.name))
        self.assertNotEqual(hash_name(label1.long_name), hash_name(label3.long_name))
        self.assertEqual(hash_name(label3.name), hash_name(label4.name))
        self.assertEqual(hash_name(label3.long_name), hash_name(label4.long_name))

        self.assertGreater(hash_name(label3.long_name), hash_name(label3.name))


class TreeTest(unittest.TestCase):

    def test_parse_dict(self):
        """Both Rust bindings accept ordered mappings and stringify values."""
        parameters = {"value": 42, "reference": "${value}", "quoted": "'hello world'"}
        base = parser.Tree().parse_str("value = original\n")
        snapshots = (
            base.parse_dict(parameters),
            parser.Tree(parser.parser.parse_dict(parameters, base.node)),
        )
        parameters["value"] = "changed"
        for snapshot in snapshots:
            parsed = parser.Parser()
            parsed.ast = snapshot
            result = next(parsed.get_dicts_gen())
            self.assertEqual(result["value"], "42")
            self.assertEqual(result["reference"], "42")
            self.assertEqual(result["quoted"], "hello world")
        with self.assertRaises(parser.ParserError):
            base.parse_dict({"value": "changed\nbroken ?! value"})
        original = parser.Parser()
        original.ast = base
        self.assertEqual(next(original.get_dicts_gen())["value"], "original")

    def test_snapshot_isolation(self):
        base = parser.Parser()
        base.parse_str("variants:\n    - a:\n    - b:\n")
        snapshot = base.ast
        expected = list(base.get_dicts_gen())
        left, right = copy.copy(base), copy.copy(base)
        self.assertIs(left.ast, snapshot)
        self.assertIs(right.ast, snapshot)

        left.parse_str("only a\nleft = 1\n")
        right.parse_str("only b\nright = 2\n")
        self.assertIsNot(left.ast, snapshot)
        self.assertIsNot(right.ast, snapshot)
        self.assertEqual(list(base.get_dicts_gen()), expected)
        self.assertEqual(len(list(left.get_dicts_gen())), 1)
        self.assertEqual(len(list(right.get_dicts_gen())), 1)
        self.assertNotIn("right", next(left.get_dicts_gen()))
        self.assertNotIn("left", next(right.get_dicts_gen()))

        detached = snapshot.node
        detached.add_content("<string>", 1, parser.LSet("leaked", "1"))
        with self.assertRaises(AttributeError):
            snapshot.node = detached
        with self.assertRaises(AttributeError):
            base.node = detached

    def test_interleaved_traversals_and_parsing(self):
        parsed = parser.Parser()
        parsed.parse_str("""
            variants:
                - test1:
                    value = one
                    suffix _s1
                - test2:
                    value = two
                    suffix _s2
            variants:
                - a:
                    suffix _sa
                - b:
                    suffix _sb
                    join test1 test2
            join a b
        """)
        snapshot = parsed.ast
        before = parsed.node.dump(0, True)
        expected = list(parsed.get_dicts_gen())
        self.assertEqual([d["name"] for d in expected],
                         ["a.test1.b.test1.test2", "a.test2.b.test1.test2"])
        first, second = parsed.get_dicts_gen(), parsed.get_dicts_gen()
        self.assertEqual(next(first), expected[0])
        self.assertEqual(next(second), expected[0])
        # extending a parser must not change either traversal already in progress
        parsed.parse_str("new_param = later\n")
        self.assertEqual(list(second), expected[1:])
        self.assertEqual(list(first), expected[1:])
        self.assertEqual(snapshot.node.dump(0, True), before)
        restored = parser.Parser()
        restored.ast = snapshot
        self.assertEqual(list(restored.get_dicts_gen()), expected)
        self.assertTrue(all(d["new_param"] == "later" for d in parsed.get_dicts_gen()))

    def test_snapshot_isolation_after_failed_traversals(self):
        parsed = parser.Parser()
        parsed.parse_str("variants:\n    - a:\n    - b:\n")
        snapshot = parsed.ast
        before = snapshot.node.dump(0, True)
        expected = list(parsed.get_dicts_gen())

        failed = copy.copy(parsed)
        self.assertIs(failed.ast, snapshot)
        failed.parse_str("only missing\n")
        failed_snapshot = failed.ast
        self.assertIsNot(failed_snapshot, snapshot)
        failed_before = failed_snapshot.node.dump(0, True)
        for _ in range(2):
            self.assertEqual(list(failed.get_dicts_gen()), [])
            self.assertIs(failed.ast, failed_snapshot)
            self.assertEqual(failed_snapshot.node.dump(0, True), failed_before)
            self.assertIs(parsed.ast, snapshot)
            self.assertEqual(snapshot.node.dump(0, True), before)
            self.assertEqual(list(parsed.get_dicts_gen()), expected)


class ParamsTest(unittest.TestCase):

    def test_cached_selection_is_detached(self):
        config = parser.Parser()
        config.parse_str("variants:\n    - a:\n    - b:\n")
        variants = list(config.get_params_gen())
        self.assertTrue(all(isinstance(item, parser.Params) for item in variants))
        variant = variants[1]
        expected = variant.get_dict()
        changed = variant.get_dict()
        changed["name"] = "changed"
        changed["dep"].append("changed")
        variant.ctx[0].name = "changed"
        self.assertEqual(variant.get_dict(), expected)
        selected = config.select(variant)
        with mock.patch.object(
            parser, "PreDict", side_effect=AssertionError("Repeated traversal")
        ):
            self.assertEqual(list(selected.iter_params()), [expected])
            self.assertIs(next(selected.get_params_gen()), variant)
            self.assertEqual(copy.copy(selected).get_params(), expected)

    def test_filters_use_saved_context(self):
        config = parser.Parser()
        config.parse_str(
            "variants os:\n    - Fedora:\n    - Ubuntu:\nvariants:\n    - qcow2:\nonly Fedora\nno raw\n"
        )
        variant = next(config.get_params_gen())
        with mock.patch.object(
            parser, "PreDict", side_effect=AssertionError("Repeated traversal")
        ):
            self.assertTrue(variant.matches("only (os=Fedora)..qcow2\nno raw\n"))
            self.assertFalse(variant.matches("only Ubuntu\n"))
            self.assertFalse(variant.matches("no Fedora\n"))
            self.assertTrue(variant.matches(""))
        self.assertGreaterEqual(len(variant.only_filters), 2)
        self.assertEqual(len(variant.no_filters), 1)
        for invalid in (
            "value = changed",
            "variants:\n    - extra:\n",
            "Fedora:\n    only qcow2\n",
            "join Fedora",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                variant.matches(invalid)

    def test_duplicate_names_keep_the_exact_branch(self):
        config = parser.Parser()
        config.parse_str(
            "variants:\n    - same:\n        value = first\n    - same:\n        value = second\n"
        )
        variant = list(config.get_params_gen())[1]
        selected = config.select(variant)
        selected.parse_dict({"extra": "later"})
        dictionaries = list(selected.iter_params())
        self.assertEqual(len(dictionaries), 1)
        self.assertEqual(dictionaries[0]["value"], "second")
        self.assertEqual(dictionaries[0]["extra"], "later")
        self.assertNotIn("extra", variant.get_dict())
        selected.parse_str("no same\n")
        self.assertEqual(list(selected.get_dicts_gen()), [])
        with self.assertRaises(parser.EmptyCartesianProduct):
            next(selected.get_params_gen())

    def test_joined_selections_survive_extension(self):
        config = parser.Parser()
        config.parse_str(
            """
            variants:
                - test1:
                    value = one
                    suffix _s1
                - test2:
                    value = two
                    suffix _s2
            variants:
                - a:
                    suffix _sa
                - b:
                    suffix _sb
                    join test1 test2
            join a b
        """
        )
        expected = list(config.iter_params())
        variants = list(config.get_params_gen())
        self.assertEqual([item.get_dict() for item in variants], expected)
        for variant, dictionary in zip(variants, expected):
            selected = config.select(variant)
            selected.parse_dict({"extra": "later"})
            self.assertEqual(
                list(selected.iter_params()), [{**dictionary, "extra": "later"}]
            )
            self.assertTrue(variant.matches("only a..b\nno missing\n"))
            self.assertEqual(
                ".".join(str(label) for label in variant.ctx), dictionary["name"]
            )

    def test_new_variants_keep_deferred_conditions(self):
        config = parser.Parser()
        config.parse_str(
            "variants:\n    - a:\n        later:\n            value = deferred\n    - b:\n"
        )
        selected = config.select(next(config.get_params_gen()))
        selected.parse_str("variants:\n    - later:\n    - other:\n")
        dictionaries = list(selected.iter_params())
        self.assertEqual(
            [item["name"] for item in dictionaries], ["later.a", "other.a"]
        )
        self.assertEqual(dictionaries[0]["value"], "deferred")
        self.assertNotIn("value", dictionaries[1])

    def test_new_join_keeps_existing_choices(self):
        config = parser.Parser()
        config.parse_str("variants:\n    - a:\n    - b:\n")
        selected = config.select(list(config.get_params_gen())[1])
        selected.parse_str(
            "variants:\n    - first:\n    - second:\njoin first second\n"
        )
        self.assertEqual(
            [item["name"] for item in selected.iter_params()], ["first.b.second.b"]
        )

    def test_changed_defaults_do_not_reuse_the_cached_dictionary(self):
        config = parser.Parser()
        config.parse_str("variants:\n    - @a:\n    - b:\n")
        variant = list(config.get_params_gen())[1]
        selected = config.select(variant)
        selected.defaults = True
        self.assertEqual(list(selected.get_dicts_gen()), [])
        config.defaults = True
        self.assertEqual(list(config.select(variant).get_dicts_gen()), [])
        selected.defaults = False
        with mock.patch.object(
            parser, "PreDict", side_effect=AssertionError("Repeated traversal")
        ):
            self.assertEqual(selected.get_params(), variant.get_dict())

    def test_unrelated_snapshot_and_empty_product(self):
        config = parser.Parser()
        config.parse_str("variants:\n    - a:\n")
        variant = next(config.get_params_gen())
        with self.assertRaises(ValueError):
            parser.Parser().select(variant)
        config.parse_dict({"extra": "later"})
        with self.assertRaises(ValueError):
            config.select(variant)
        config.parse_str("no a\n")
        with self.assertRaises(parser.EmptyCartesianProduct):
            next(config.get_params_gen())


class NodeTest(unittest.TestCase):

    def test_initialization(self):
        node = parser.Node()
        self.assertEqual(node.var_name, [])
        self.assertEqual(node.name, [])
        self.assertEqual(node.filename, "")
        self.assertEqual(node.dep, [])
        self.assertEqual(node.get_content(), [])
        self.assertEqual(node.get_children(), [])
        self.assertEqual(node.labels, [])
        self.assertFalse(node.append_to_shortname)
        self.assertFalse(node.default)

    def test_process_content_operators(self):
        """Check that operators are all kept in new content."""
        node = parser.Node()
        op1 = parser.LSet("a", "b")
        op2 = parser.LAppend("c", "d")
        op3 = parser.LPrepend("e", "f")
        content = [
            ("<string>", 1, op1),
            ("<string>", sys.maxsize + 1, op2),
            ("<string>", None, op3)
        ]
        node.swap_content(content)

        ctx, labels = [], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, content)
        self.assertEqual(failed_filters, [])
        with self.assertRaises(OverflowError):
            node.add_content("<string>", -1, op1)

    def test_process_content_only_filter(self):
        """Check that a context matching only filter is removed or else failed."""
        node = parser.Node()
        op = parser.LSet("a", "b")
        label_x = parser.Label("x")
        label_y = parser.Label("y")
        only = parser.OnlyFilter([[[label_x]]], "x")
        content = [
            ("<string>", 1, op),
            ("<string>", 2, only)
        ]
        node.swap_content(content)

        # remove as irrelevant if matches
        ctx, labels = [label_x], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, [("<string>", 1, op)])
        self.assertEqual(failed_filters, [])

        # consider as failed if does not match
        ctx, labels = [label_y], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, [("<string>", 1, op)])
        self.assertEqual(failed_filters, [("<string>", 2, only)])

        # postpone if ambiguous
        ctx, labels = [label_y], [label_x]
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op))
        self.assertEqual(new_content[1], ("<string>", 2, only))
        self.assertEqual(failed_filters, [])

    def test_process_content_no_filter(self):
        """Check that a context matching no filter is failed or else removed."""
        node = parser.Node()
        op = parser.LSet("a", "b")
        label_x = parser.Label("x")
        label_y = parser.Label("y")
        no = parser.NoFilter([[[label_x]]], "x")
        content = [
            ("<string>", 1, op),
            ("<string>", 2, no)
        ]
        node.swap_content(content)

        # consider as failed if matches
        ctx, labels = [label_x], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, [("<string>", 1, op)])
        self.assertEqual(failed_filters, [("<string>", 2, no)])

        # remove as irrelevant if does not match
        ctx, labels = [label_y], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, [("<string>", 1, op)])
        self.assertEqual(failed_filters, [])

        # postpone if ambiguous
        ctx, labels = [label_y], [label_x]
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op))
        self.assertEqual(new_content[1], ("<string>", 2, no))
        self.assertEqual(failed_filters, [])

    def test_process_content_condition_filter(self):
        """Check that a context matching condition filter is unpacked or else not unpacked."""
        node = parser.Node()
        op1 = parser.LSet("a", "b")
        label_x = parser.Label("x")
        label_y = parser.Label("y")
        conditional_node = parser.Node()
        conditional_node.condition = parser.Condition([[[label_x]]], "x")
        op2 = parser.LSet("c", "d")
        conditional_node.add_content("<string>", 3, op2)
        content = [
            ("<string>", 1, op1),
            ("<string>", 2, conditional_node)
        ]
        node.swap_content(content)

        # unpack if matches
        ctx, labels = [label_x], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(new_content[1], ("<string>", 3, op2))
        self.assertEqual(failed_filters, [])

        # do not unpack if does not match
        ctx, labels = [label_y], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 1)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(failed_filters, [])

        # postpone if ambiguous
        ctx, labels = [label_y], [label_x]
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(new_content[1], ("<string>", 2, conditional_node))
        self.assertEqual(failed_filters, [])

    def test_process_content_negative_condition_filter(self):
        """Check that a context matching negative condition filter is unpacked or else not unpacked."""
        node = parser.Node()
        op1 = parser.LSet("a", "b")
        label_x = parser.Label("x")
        label_y = parser.Label("y")
        conditional_node = parser.Node()
        conditional_node.condition = parser.NegativeCondition([[[label_x]]], "x")
        op2 = parser.LSet("c", "d")
        conditional_node.add_content("<string>", 3, op2)
        content = [
            ("<string>", 1, op1),
            ("<string>", 2, conditional_node)
        ]
        node.swap_content(content)

        # unpack if does not match
        ctx, labels = [label_x], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 1)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(failed_filters, [])

        # do not unpack if matches
        ctx, labels = [label_y], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(new_content[1], ("<string>", 3, op2))
        self.assertEqual(failed_filters, [])

        # postpone if ambiguous
        ctx, labels = [label_y], [label_x]
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(new_content[1], ("<string>", 2, conditional_node))
        self.assertEqual(failed_filters, [])

    def test_process_content_nested_condition_with_operator(self):
        """Check that operators inside matched Condition blocks are unpacked correctly."""
        node = parser.Node()
        op1 = parser.LSet("a", "b")
        label_x = parser.Label("x")
        label_y = parser.Label("y")
        conditional_node = parser.Node()
        conditional_node.condition = parser.Condition([[[label_x]]], "x")
        op2 = parser.LSet("c", "d")
        conditional_node.add_content("<string>", 3, op2)
        nested_only = parser.OnlyFilter([[[label_y]]], "y")
        conditional_node.add_content("<string>", 4, nested_only)
        content = [
            ("<string>", 1, op1),
            ("<string>", 2, conditional_node)
        ]
        node.swap_content(content)

        # unpack if matches but expect nested filter to not match and fail the unpacking
        ctx, labels = [label_x], []
        new_content, failed_filters, failed_cond_filters = node.process_content(ctx, labels)
        self.assertEqual(len(new_content), 2)
        self.assertEqual(new_content[0], ("<string>", 1, op1))
        self.assertEqual(new_content[1], ("<string>", 3, op2))
        self.assertEqual(failed_filters, [("<string>", 2, conditional_node)])
        self.assertEqual(failed_cond_filters, [("<string>", 4, nested_only)])

    def test_process_content_empty(self):
        """Check that empty content is handled correctly."""
        node = parser.Node()
        label = parser.Label("x")

        ctx, labels = [], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, [])
        self.assertEqual(failed_filters, [])

        ctx, labels = [label], []
        new_content, failed_filters, _ = node.process_content(ctx, labels)
        self.assertEqual(new_content, [])
        self.assertEqual(failed_filters, [])

    def test_join_names(self):
        for prefix in ("test1", "é", "漢"):
            self.assertEqual(parser.Node.join_names(f"{prefix}.subtest1", f"{prefix}.subtest2"),
                             f"{prefix}.subtest1.subtest2")
        self.assertEqual(parser.Node.join_names("é", "é"), "é.é")

    def test_dump(self):
        node = parser.Node()
        empty_dumped_str = node.dump(0)
        self.assertRegex(empty_dumped_str, r"name:.*\nvariable name:.*\ncontent:.*")

        node.name = [parser.Label("test_name")]
        node.var_name = [parser.Label("test_var_name")]
        node.add_content("test_content", 0, parser.LString("test_content"))
        dump_str = node.dump(2)
        expected_str = "  name: [test_name]\n  variable name: [test_var_name]\n  content: [ContentStep { filename: \"test_content\", linenum: Some(0), content_type: Tokens(LString(\"test_content\")) }]"
        self.assertEqual(expected_str, dump_str)

    def test_dump_with_recurse(self):
        parent_node = parser.Node()
        child_node = parser.Node()
        child_node.name = [parser.Label("child_name")]
        parent_node.append_child(child_node)
        dump_str = parent_node.dump(0, recurse=True)
        expected_str = "name: []\nvariable name: []\ncontent: []\n   name: [child_name]\n   variable name: []\n   content: []"
        self.assertEqual(expected_str, dump_str)


class PreDictTest(unittest.TestCase):

    def setUp(self):
        self.pre_dict = parser.PreDict()
        # use this for some preconditions speedup
        self.parser = parser.Parser()

    def test_default_properties(self):
        pd = parser.PreDict()
        self.assertEqual(pd.ctx, [])
        self.assertEqual(pd.content, [])
        self.assertEqual(pd.shortname, [])
        self.assertEqual(pd.dep, [])
        self.assertEqual(pd.branch, [])
        self.assertEqual(pd.route, [])
        # str should include class name for debugging purposes
        self.assertIn(str(pd), "PreDict(ctx=[], content=[], shortname=[], dep=[])")

    def test_init_with_values(self):
        lab = parser.Label("a")
        op = parser.LSet("key", "value")
        pd = parser.PreDict(
            ctx=[lab],
            content=[("<string>", 1, op)],
            shortname=[lab],
            dep=["dep1"]
        )
        self.assertEqual(pd.ctx, [lab])
        self.assertEqual(pd.content, [("<string>", 1, op)])
        self.assertEqual(pd.shortname, [lab])
        self.assertEqual(pd.dep, ["dep1"])
        self.assertEqual(pd.branch, [])
        self.assertEqual(pd.route, [])

    def test_update_from_node_reset(self):
        pd = parser.PreDict()

        node = parser.Node()
        node.name = [parser.Label("n")]
        node.append_to_shortname = True
        node.dep = [[[parser.Label("dep1")]]]
        op = parser.LSet("k", "v")
        node.add_content("<file>", 1, op)

        # pre-dict is updated properly with a node
        updated = pd.update_from_node(node)
        self.assertTrue(updated)
        # ctx/shortname/dep/content should be updated accordingly
        self.assertEqual(pd.ctx, [parser.Label("n")])
        self.assertEqual(pd.shortname, [parser.Label("n")])
        self.assertEqual(pd.dep, ["dep1"])
        self.assertEqual(pd.content, [("<file>", 1, op)])
        # route should have grown by one entry
        self.assertEqual(pd.branch, [node])
        self.assertEqual(pd.route, [None])

        node2 = parser.Node()
        node2.name = [parser.Label("m")]
        node2.append_to_shortname = True
        node2.dep = [[[parser.Label("dep2")]]]
        op2 = parser.LSet("k2", "v2")
        node2.add_content("<file>", 2, op2)

        # pre-dict is updated additively with an extra node
        updated = pd.update_from_node(node2)
        self.assertTrue(updated)
        # ctx/shortname/dep/content should be updated accordingly
        self.assertEqual(pd.ctx, [parser.Label("n"), parser.Label("m")])
        self.assertEqual(pd.shortname, [parser.Label("n"), parser.Label("m")])
        self.assertEqual(pd.dep, ["dep1", "n.dep2"])
        self.assertEqual(pd.content, [("<file>", 1, op), ("<file>", 2, op2)])
        # route should have grown by one entry
        self.assertEqual(pd.branch, [node, node2])
        self.assertEqual(pd.route, [None, None])

        # pre-dict can then be reverted to updated state from previous node
        pd.reset_from_last_node()
        self.assertEqual(pd.ctx, [parser.Label("n")])
        self.assertEqual(pd.shortname, [parser.Label("n")])
        self.assertEqual(pd.dep, ["dep1"])
        self.assertEqual(pd.content, [("<file>", 1, op)])
        self.assertEqual(pd.branch, [node])
        self.assertIsNone(pd.route[-1])

        seeded = parser.PreDict(ctx=[parser.Label("seed")])
        for _ in range(2):
            seeded.reset_from_last_node()
        self.assertTrue(seeded.update_from_node(node))
        self.assertEqual(seeded.get_dicts()["name"], "seed.n")

    def test_update_from_node_failed(self):
        pd = parser.PreDict()

        node = parser.Node()
        node.name = [parser.Label("n")]
        node.append_to_shortname = True
        node.dep = [[[parser.Label("dep1")]]]
        op = parser.LSet("k", "v")
        node.add_content("<file>", 1, op)
        filter = parser.OnlyFilter([[[parser.Label("m")]]], "m")
        node.add_content("<file>", 2, filter)

        updated = pd.update_from_node(node)
        self.assertFalse(updated)
        # ctx/shortname/dep/content should be updated accordingly
        self.assertEqual(pd.ctx, node.name)
        self.assertEqual(pd.shortname, node.name)
        self.assertEqual(pd.dep, ["dep1"])
        self.assertEqual(pd.final_content, [("<file>", 1, op)])
        # route should still grow
        self.assertEqual(pd.branch, [node])
        self.assertEqual(pd.route, [None])

    def test_get_dict(self):
        lab = parser.Label("a")
        op = parser.LSet("key", "value")
        pd = parser.PreDict(
            ctx=[lab],
            content=[("<string>", 1, op)],
            shortname=[lab],
            dep=["dep1"]
        )
        self.assertEqual(
            pd.get_dict(),
            {"dep": ["dep1"], "key": "value", "name": "a", "shortname": "a"}
        )

        node = parser.Node()
        node.name = [parser.Label("n")]
        node.append_to_shortname = True
        node.dep = [[[parser.Label("dep2")]]]
        op = parser.LSet("key2", "value2")
        node.add_content("<file>", 1, op)
        updated = pd.update_from_node(node)
        self.assertTrue(updated)
        self.assertEqual(
            pd.get_dict(),
            {
                "name": "a.n",
                "shortname": "a.n",
                "dep": ["dep1", "a.dep2"],
                "key": "value",
                "key2": "value2",
            }
        )

    def test_get_dicts_plain(self):
        self.parser.parse_str("variants:\n  - test:\n    key = value\n")
        parent_node = self.parser.node
        node = parent_node.get_children()[0]
        child_node = node.get_children()[0]

        # pre-dict cache stored after plain dictionary getter call
        pre_dict = parser.PreDict()
        pre_dict.update_from_node(self.parser.node)
        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "test")
        self.assertEqual(d["_name_map_file"]["<string>"], "test")
        self.assertEqual(d["key"], "value")
        cached_content = pre_dict.content
        self.assertEqual(len(cached_content), 3)
        self.assertEqual(pre_dict.branch, [parent_node, node, child_node])
        self.assertEqual(pre_dict.route, [0, 0, 0])
        self.assertIsNone(pre_dict.get_dicts())

        # plain dictionary getter reuses pre-dict cache
        d["key2"] = "value2"
        op = parser.LSet("key2", "value2")
        self.parser.filename = "testfile"
        pre_dict = parser.PreDict(content=[(self.parser.filename, 3, op)])
        pre_dict.update_from_node(self.parser.node)
        self.assertEqual(pre_dict.get_dicts(), d)
        self.assertEqual(len(pre_dict.content), 4)
        self.assertEqual(pre_dict.content[0], (self.parser.filename, 3, op))
        self.assertEqual(pre_dict.content[1:], cached_content)

        # start node traverses the route completely as it finds no other dict
        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [1])
        # leaf node can only give one dictionary
        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [1])

        # gets a dict from a sub-route when child node is initial node
        pre_dict = parser.PreDict(content=[(self.parser.filename, 3, op)])
        pre_dict.update_from_node(child_node)
        d0 = pre_dict.get_dicts()
        self.assertEqual(d0["name"], "")
        self.assertEqual(d0["key2"], "value2")
        self.assertEqual(pre_dict.route, [0])
        self.assertIsNone(pre_dict.get_dicts())

        # intermediate node expands the route again then completes for its depth
        pre_dict = parser.PreDict(content=[(self.parser.filename, 3, op)])
        pre_dict.update_from_node(node)
        self.assertEqual(pre_dict.get_dicts(), d)
        self.assertEqual(pre_dict.route, [0, 0])
        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [1])
        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [1])

    def test_get_dicts_plain_deep(self):
        self.parser.parse_str("""
            k1 = v0
            k2 = v0
            ka = v0
            kb = v0
            variants:
                - test1:
                    k1 = v1
                - test2:
                    k2 = v2
            variants:
                - a:
                    ka = va
                - b:
                    kb = vb
        """)
        pre_dict = parser.PreDict()
        pre_dict.update_from_node(self.parser.node)

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test1")
        self.assertEqual(d["_name_map_file"]["<string>"], "a.test1")
        self.assertEqual(d["ka"], "va")
        self.assertEqual(d["kb"], "v0")
        self.assertEqual(d["k1"], "v1")
        self.assertEqual(d["k2"], "v0")
        self.assertEqual(pre_dict.route, [0, 0, 0, 0, 0])

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test2")
        self.assertEqual(d["_name_map_file"]["<string>"], "a.test2")
        self.assertEqual(d["ka"], "va")
        self.assertEqual(d["kb"], "v0")
        self.assertEqual(d["k1"], "v0")
        self.assertEqual(d["k2"], "v2")
        self.assertEqual(pre_dict.route, [0, 0, 1, 0, 0])

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "b.test1")
        self.assertEqual(d["_name_map_file"]["<string>"], "b.test1")
        self.assertEqual(d["ka"], "v0")
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["k1"], "v1")
        self.assertEqual(d["k2"], "v0")
        self.assertEqual(pre_dict.route, [1, 0, 0, 0, 0])

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "b.test2")
        self.assertEqual(d["_name_map_file"]["<string>"], "b.test2")
        self.assertEqual(d["ka"], "v0")
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["k1"], "v0")
        self.assertEqual(d["k2"], "v2")
        self.assertEqual(pre_dict.route, [1, 0, 1, 0, 0])
        self.assertIsNone(pre_dict.get_dicts())

        # no more dictionaries
        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [2])

    def test_get_dicts_plain_deep_filtered(self):
        self.parser.parse_str("""
            variants:
                - test1:
                    k1 = v1
                - test2:
                    k2 = v2
                    no b
            variants:
                - a:
                    ka = va
                    only test2
                - b:
                    kb = vb
        """)
        pre_dict = parser.PreDict()
        pre_dict.update_from_node(self.parser.node)

        # skip a.test1
        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test2")
        self.assertEqual(d["ka"], "va")
        self.assertEqual(d["k2"], "v2")
        self.assertEqual(pre_dict.route, [0, 0, 1, 0, 0])

        # skip b.test2
        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "b.test1")
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["k1"], "v1")
        self.assertEqual(pre_dict.route, [1, 0, 0, 0, 0])
        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [2])

    def test_get_dicts_joined(self):
        self.parser.parse_str("variants:\n  - test1:\n    key1 = value1\n  - test2:\n    key2 = value2\njoin test1 test2\n")
        filename, linenum, join_filter = self.parser.node.get_content()[-1]
        joins = [(filename, linenum, parser.OnlyFilter([[[parser.Label("test1")]]], join_filter.line)),
                 (filename, linenum, parser.OnlyFilter([[[parser.Label("test2")]]], join_filter.line))]
        pre_dict = parser.PreDict()

        pre_dict.update_from_node(self.parser.node)
        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "test1.test2")
        self.assertEqual(d["key1"], "value1")
        self.assertEqual(d["key2"], "value2")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(pre_dict.joins, [joins])
        self.assertEqual(len(pre_dict.join_dicts), 1)
        self.assertEqual(len(pre_dict.join_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_dicts[-1][0]["name"], "test1")
        self.assertEqual(pre_dict.join_dicts[-1][1]["name"], "test2")
        self.assertEqual(len(pre_dict.join_pre_dicts), 1)
        self.assertEqual(len(pre_dict.join_pre_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_pre_dicts[-1][0].branch[0], self.parser.node)
        self.assertIn(joins[0], pre_dict.join_pre_dicts[-1][0].content)
        self.assertEqual(pre_dict.join_pre_dicts[-1][1].branch[0], self.parser.node)
        self.assertIn(joins[1], pre_dict.join_pre_dicts[-1][1].content)

    def test_get_dicts_joined_with_initial_state(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                parsed = parser.Parser()
                config = "trace = start\nvariants:\n    - a:\n    - b:\n"
                if nested:
                    config += "variants:\n    - parent:\n        join a b\n"
                else:
                    config += "join a b\n"
                parsed.parse_str(config)
                pre_dict = parser.PreDict(
                    ctx=[parser.Label("seed")],
                    shortname=[parser.Label("s")],
                    dep=["seed_dep"],
                    content=[("<seed>", 1, parser.LAppend("trace", " seed"))],
                )
                self.assertTrue(pre_dict.update_from_tree(parsed.ast))

                d = pre_dict.get_dicts()
                prefix = "parent." if nested else ""
                self.assertEqual(d["name"], "seed." + prefix + "a.b")
                self.assertEqual(d["shortname"], "s." + prefix + "a.b")
                self.assertEqual(d["dep"], ["seed_dep"])
                self.assertEqual(d["trace"], "start seed")
                self.assertIsNone(pre_dict.get_dicts())

    def test_get_dicts_joined_deep(self):
        self.parser.parse_str("""
            k1 = v0
            k2 = v0
            ka = v0
            kb = v0
            variants:
                - test1:
                    k1 = v1
                - test2:
                    k2 = v2
            variants:
                - a:
                    ka = va
                - b:
                    kb = vb
            join a b
        """)
        filename, linenum, join_filter = self.parser.node.get_content()[-1]
        joins = [(filename, linenum, parser.OnlyFilter([[[parser.Label("a")]]], join_filter.line)),
                 (filename, linenum, parser.OnlyFilter([[[parser.Label("b")]]], join_filter.line))]
        pre_dict = parser.PreDict()
        pre_dict.update_from_node(self.parser.node)
        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test1.b.test1")
        # b variant contains overwriting default value for ka
        self.assertEqual(d["ka"], "v0")
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["k1"], "v1")
        self.assertEqual(d["k2"], "v0")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(pre_dict.joins, [joins])
        self.assertEqual(len(pre_dict.join_dicts), 1)
        self.assertEqual(len(pre_dict.join_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_dicts[-1][0]["name"], "a.test1")
        self.assertEqual(pre_dict.join_dicts[-1][1]["name"], "b.test1")
        self.assertEqual(len(pre_dict.join_pre_dicts), 1)
        self.assertEqual(len(pre_dict.join_pre_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_pre_dicts[-1][0].branch[0], self.parser.node)
        self.assertIn(joins[0], pre_dict.join_pre_dicts[-1][0].content)
        self.assertEqual(pre_dict.join_pre_dicts[-1][1].branch[0], self.parser.node)
        self.assertIn(joins[1], pre_dict.join_pre_dicts[-1][1].content)

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test1.b.test2")
        # b variant contains overwriting default value for ka
        self.assertEqual(d["ka"], "v0")
        self.assertEqual(d["kb"], "vb")
        # b.test2 variant contains overwriting default value for k1
        self.assertEqual(d["k1"], "v0")
        self.assertEqual(d["k2"], "v2")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(pre_dict.joins, [joins])
        self.assertEqual(len(pre_dict.join_dicts), 1)
        self.assertEqual(len(pre_dict.join_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_dicts[-1][0]["name"], "a.test1")
        self.assertEqual(pre_dict.join_dicts[-1][1]["name"], "b.test2")
        self.assertEqual(len(pre_dict.join_pre_dicts), 1)
        self.assertEqual(len(pre_dict.join_pre_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_pre_dicts[-1][0].branch[0], self.parser.node)
        self.assertIn(joins[0], pre_dict.join_pre_dicts[-1][0].content)
        self.assertEqual(pre_dict.join_pre_dicts[-1][1].branch[0], self.parser.node)
        self.assertIn(joins[1], pre_dict.join_pre_dicts[-1][1].content)

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test2.b.test1")
        # b variant contains overwriting default value for ka
        self.assertEqual(d["ka"], "v0")
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["k1"], "v1")
        # b.test1 variant contains overwriting default value for k2
        self.assertEqual(d["k2"], "v0")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(pre_dict.joins, [joins])
        self.assertEqual(len(pre_dict.join_dicts), 1)
        self.assertEqual(len(pre_dict.join_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_dicts[-1][0]["name"], "a.test2")
        self.assertEqual(pre_dict.join_dicts[-1][1]["name"], "b.test1")
        self.assertEqual(len(pre_dict.join_pre_dicts), 1)
        self.assertEqual(len(pre_dict.join_pre_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_pre_dicts[-1][0].branch[0], self.parser.node)
        self.assertIn(joins[0], pre_dict.join_pre_dicts[-1][0].content)
        self.assertEqual(pre_dict.join_pre_dicts[-1][1].branch[0], self.parser.node)
        self.assertIn(joins[1], pre_dict.join_pre_dicts[-1][1].content)

        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "a.test2.b.test2")
        # b variant contains overwriting default value for ka
        self.assertEqual(d["ka"], "v0")
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["k1"], "v0")
        self.assertEqual(d["k2"], "v2")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(pre_dict.joins, [joins])
        self.assertEqual(len(pre_dict.join_dicts), 1)
        self.assertEqual(len(pre_dict.join_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_dicts[-1][0]["name"], "a.test2")
        self.assertEqual(pre_dict.join_dicts[-1][1]["name"], "b.test2")
        self.assertEqual(len(pre_dict.join_pre_dicts), 1)
        self.assertEqual(len(pre_dict.join_pre_dicts[-1]), 2)
        self.assertEqual(pre_dict.join_pre_dicts[-1][0].branch[0], self.parser.node)
        self.assertIn(joins[0], pre_dict.join_pre_dicts[-1][0].content)
        self.assertEqual(pre_dict.join_pre_dicts[-1][1].branch[0], self.parser.node)
        self.assertIn(joins[1], pre_dict.join_pre_dicts[-1][1].content)

        self.assertIsNone(pre_dict.get_dicts())
        self.assertIsNone(pre_dict.get_dicts())

    def test_get_dicts(self):
        self.parser.parse_str("""
            k1 = v0
            k2 = v0
            ka = v0
            kb = v0
            variants:
                - test1:
                    k1 = v1
                    suffix _s1
                - test2:
                    k2 = v2
                    suffix _s2
            variants:
                - a:
                    ka = va
                    join test1 test2
                - b:
                    kb = vb
                    join test1 test2
        """)
        pre_dict = parser.PreDict()
        pre_dict.update_from_node(self.parser.node)

        d = pre_dict.get_dicts(dropsufs=True)
        self.assertEqual(d["name"], "a.test1.test2")
        # variant local parameter is overwritten
        self.assertEqual(d["ka"], "va")
        self.assertEqual(d["ka_s1"], "v0")
        self.assertEqual(d["ka_s2"], "v0")
        # variant default parameter is not overwritten
        self.assertEqual(d["kb"], "v0")
        self.assertNotIn("kb_s1", d)
        self.assertNotIn("kb_s2", d)
        # joined default and overwritten parameters
        self.assertNotIn("k1", d)
        self.assertEqual(d["k1_s1"], "v1")
        self.assertEqual(d["k1_s2"], "v0")
        self.assertNotIn("k2", d)
        self.assertEqual(d["k2_s1"], "v0")
        self.assertEqual(d["k2_s2"], "v2")
        self.assertEqual(pre_dict.route, [0, None])
        self.assertEqual(len(pre_dict.joins), 2)
        self.assertIsNone(pre_dict.joins[0])
        self.assertIsNotNone(pre_dict.joins[1])

        d = pre_dict.get_dicts(dropsufs=True)
        self.assertEqual(d["name"], "b.test1.test2")
        # variant default parameter is not overwritten
        self.assertEqual(d["ka"], "v0")
        self.assertNotIn("ka_s1", d)
        self.assertNotIn("ka_s2", d)
        # variant local parameter is overwritten
        self.assertEqual(d["kb"], "vb")
        self.assertEqual(d["kb_s1"], "v0")
        self.assertEqual(d["kb_s2"], "v0")
        # joined default and overwritten parameters
        self.assertNotIn("k1", d)
        self.assertEqual(d["k1_s1"], "v1")
        self.assertEqual(d["k1_s2"], "v0")
        self.assertNotIn("k2", d)
        self.assertEqual(d["k2_s1"], "v0")
        self.assertEqual(d["k2_s2"], "v2")
        self.assertEqual(pre_dict.route, [1, None])
        self.assertEqual(len(pre_dict.joins), 2)
        self.assertIsNone(pre_dict.joins[0])
        self.assertIsNotNone(pre_dict.joins[1])

        self.assertIsNone(pre_dict.get_dicts())
        self.assertEqual(pre_dict.route, [2])
        self.assertEqual(len(pre_dict.joins), 1)
        self.assertIsNone(pre_dict.joins[0])

    def test_get_dicts_copied_predict_state(self):
        self.parser.parse_str("""
            variants:
                - x:
                    value = x
                    suffix _x
                - y:
                    value = y
                    suffix _y
            variants:
                - a:
                - b:
                    join x y
            join a b
            variants:
                - p:
                - q:
        """)
        pre_dict = parser.PreDict()
        self.assertTrue(pre_dict.update_from_tree(self.parser.ast))
        self.assertEqual(pre_dict.get_dicts(dropsufs=True)["name"], "p.a.x.b.x.y")
        copied = copy.copy(pre_dict)
        remaining = list(iter(lambda: pre_dict.get_dicts(dropsufs=True), None))
        self.assertEqual([d["name"] for d in remaining],
                         ["p.a.y.b.x.y", "q.a.x.b.x.y", "q.a.y.b.x.y"])
        # copying a continuation must preserve its complete remaining output and allow each traversal to finish independently
        self.assertEqual(list(iter(lambda: copied.get_dicts(dropsufs=True), None)), remaining)
        self.assertIsNone(pre_dict.get_dicts())
        self.assertIsNone(copied.get_dicts())

    def test_get_dicts_readonly_predict_state(self):
        pre_dict = parser.PreDict()
        with self.assertRaisesRegex(RuntimeError, "Pre-dictionary needs at least one node"):
            pre_dict.get_dicts()

        self.parser.parse_str(
            "variants:\n    - x:\n    - y:\n"
            "variants:\n    - a:\n    - b:\njoin a b\n"
        )
        self.assertTrue(pre_dict.update_from_tree(self.parser.ast))
        self.assertEqual(pre_dict.get_dicts()["name"], "a.x.b.x")
        for field in ("branch", "route", "ctx", "shortname", "content", "final_content", "dep",
                      "joins", "join_dicts", "join_pre_dicts"):
            with self.subTest(readonly=field):
                with self.assertRaises(AttributeError):
                    setattr(pre_dict, field, [])

        copied = copy.copy(pre_dict)
        remaining = list(iter(copied.get_dicts, None))
        self.assertEqual([d["name"] for d in remaining],
                         ["a.x.b.y", "a.y.b.x", "a.y.b.y"])
        self.assertEqual(list(iter(pre_dict.get_dicts, None)), remaining)
        self.assertIsNone(pre_dict.get_dicts())

    def test_get_dicts_zero(self):
        self.assertEqual(list(self.parser.get_dicts_gen()), [])

    def test_get_dicts_single(self):
        self.parser.parse_str("variants:\n  - test1:\n    key1 = value1\n")
        op2 = parser.LSet("key2", "value2")
        self.parser.filename = "testfile"

        # case of redundant filter to be removed from pre-dict content
        filter = parser.OnlyFilter([[[parser.Label("test1")]]], "test1")
        pre_dict = parser.PreDict(
            content=[
                (self.parser.filename, 4, op2),
                (self.parser.filename, 5, filter),
            ],
        )
        pre_dict.update_from_node(self.parser.node)
        d = pre_dict.get_dicts()
        self.assertEqual(d["name"], "test1")
        self.assertEqual(d["_name_map_file"]["<string>"], "test1")
        self.assertEqual(d["key1"], "value1")
        self.assertEqual(d["key2"], "value2")
        self.assertIn((self.parser.filename, 5, filter), pre_dict.content)
        self.assertNotIn((self.parser.filename, 5, filter), pre_dict.final_content)
        self.assertIsNone(pre_dict.get_dicts())

    def test_get_dicts_join_plain_mix(self):
        self.parser.parse_str("""
            k1 = v0
            k2 = v0
            ka = v0
            kb = v0
            variants:
                - test1:
                    k1 = v1
                    suffix _s1
                - test2:
                    k2 = v2
                    suffix _s2
            variants:
                - a:
                    ka = va
                    suffix _sa
                - b:
                    kb = vb
                    suffix _sb
                    join test1 test2
            join a b
        """)
        pre_dict = parser.PreDict()
        pre_dict.update_from_node(self.parser.node)

        d = pre_dict.get_dicts(dropsufs=True)
        self.assertEqual(d["name"], "a.test1.b.test1.test2")
        # default is replaced with suffixed parameter
        self.assertNotIn("ka", d)
        self.assertEqual(d["ka_sa"], "va")
        # double suffixes for a.test1 and b.test1 and b.test2
        self.assertEqual(d["ka_sa_s1"], "v0")
        self.assertEqual(d["ka_sb_s1"], "v0")
        self.assertEqual(d["ka_sb_s2"], "v0")
        # same as above
        self.assertNotIn("kb", d)
        self.assertEqual(d["kb_sb"], "vb")
        self.assertEqual(d["ka_sa_s1"], "v0")
        self.assertEqual(d["kb_sb_s2"], "v0")
        self.assertEqual(d["kb_sa_s1"], "v0")
        self.assertNotIn("k1", d)
        # two test1 overwrites
        self.assertEqual(d["k1_sa_s1"], "v1")
        self.assertEqual(d["k1_sb_s1"], "v1")
        # one test1 default
        self.assertEqual(d["k1_sb_s2"], "v0")
        self.assertNotIn("k2", d)
        # two test2 defaults
        self.assertEqual(d["k2_sa_s1"], "v0")
        self.assertEqual(d["k2_sb_s1"], "v0")
        # one test2 overwrite
        self.assertEqual(d["k2_sb_s2"], "v2")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(len(pre_dict.joins), 1)
        self.assertIsNotNone(pre_dict.joins[0])

        d = pre_dict.get_dicts(dropsufs=True)
        self.assertEqual(d["name"], "a.test2.b.test1.test2")
        self.assertEqual(pre_dict.route, [None])
        self.assertEqual(len(pre_dict.joins), 1)
        self.assertIsNotNone(pre_dict.joins[0])

        self.assertIsNone(pre_dict.get_dicts(dropsufs=True))
        self.assertEqual(pre_dict.route, [2])
        self.assertEqual(len(pre_dict.joins), 1)
        self.assertIsNotNone(pre_dict.joins[0])


class ReaderTest(unittest.TestCase):

    def test_initialization(self):
        s = "line1\nline2\n  line3\n"
        reader = parser.Reader(content=s)
        self.assertEqual(reader.filename, "<string>")
        self.assertEqual(len(reader.lines), 3)
        self.assertEqual(reader.lines[0], ("line1", 0, 1))
        self.assertEqual(reader.lines[1], ("line2", 0, 2))
        self.assertEqual(reader.lines[2], ("line3", 2, 3))

    def test_initialization_filename(self):
        with tempfile.NamedTemporaryFile() as temp_file:
            temp_file.write(b"line1\nline2\n  line3\n")
            temp_file.flush()
            temp_file_name = temp_file.name
            reader = parser.Reader(filename=temp_file_name)
        self.assertEqual(reader.filename, temp_file_name)
        self.assertEqual(len(reader.lines), 3)
        self.assertEqual(reader.lines[0], ("line1", 0, 1))
        self.assertEqual(reader.lines[1], ("line2", 0, 2))
        self.assertEqual(reader.lines[2], ("line3", 2, 3))

    def test_initialization_comments(self):
        s = "line1\nline2\n#line3\n  line4\n//line5\nline6\n"
        reader = parser.Reader(content=s)
        self.assertEqual(reader.filename, "<string>")
        self.assertEqual(len(reader.lines), 4)
        self.assertEqual(reader.lines[0], ("line1", 0, 1))
        self.assertEqual(reader.lines[1], ("line2", 0, 2))
        self.assertEqual(reader.lines[2], ("line4", 2, 4))
        self.assertEqual(reader.lines[3], ("line6", 0, 6))

    def test_initialization_tabs(self):
        s = "line1\nline2  \n  line3	\n"
        reader = parser.Reader(content=s)
        self.assertEqual(reader.filename, "<string>")
        self.assertEqual(len(reader.lines), 3)
        self.assertEqual(reader.lines[0], ("line1", 0, 1))
        self.assertEqual(reader.lines[1], ("line2", 0, 2))
        self.assertEqual(reader.lines[2], ("line3", 2, 3))

    def test_get_next_line(self):
        s = "line1\nline2\n  line3\nline4\n"
        reader = parser.Reader(content=s)
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, "line1")
        self.assertEqual(indent, 0)
        self.assertEqual(linenum, 1)
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, "line2")
        self.assertEqual(indent, 0)
        self.assertEqual(linenum, 2)
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, "line3")
        self.assertEqual(indent, 2)
        self.assertEqual(linenum, 3)
        line, indent, linenum = reader.get_next_line(2)
        self.assertEqual(line, None)
        self.assertEqual(indent, 0)
        self.assertEqual(linenum, 4)
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, "line4")
        self.assertEqual(indent, 0)
        self.assertEqual(linenum, 4)
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, None)
        self.assertIsNone(indent)
        self.assertIsNone(linenum)

    def test_set_next_line(self):
        s = "line1\nline2\n  line3\n"
        reader = parser.Reader(content=s)
        reader.set_next_line("new line", 1, 4)
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, "new line")
        self.assertEqual(indent, 1)
        self.assertEqual(linenum, 4)
        reader.set_next_line("wide line", sys.maxsize + 1, sys.maxsize + 1)
        self.assertEqual(reader.get_next_line(None), ("wide line", sys.maxsize + 1, sys.maxsize + 1))
        line, indent, linenum = reader.get_next_line(None)
        self.assertEqual(line, "line1")
        self.assertEqual(indent, 0)
        self.assertEqual(linenum, 1)


class LexerTest(unittest.TestCase):

    def setUp(self):
        self.sample_text = "variants: test\n  only test\n  no test\n  join test\n  suffix test\n  include test\n  del test\n  !test\n"
        self.lexer = parser.Lexer(content=self.sample_text)

    def test_initialization(self):
        self.assertEqual(self.lexer.filename, "<string>")
        self.assertIsNone(self.lexer.line)
        self.assertIsNone(self.lexer.linenum)
        self.assertFalse(self.lexer.ignore_white)
        self.assertFalse(self.lexer.rest_as_string)
        self.assertIsNone(self.lexer.prev_indent)

    def test_set_prev_indent(self):
        self.lexer.set_prev_indent(4)
        self.assertEqual(self.lexer.prev_indent, 4)
        token = self.lexer.get_next_token()
        self.assertIsInstance(token, parser.LEndBlock)
        self.assertEqual(token.length, 0)
        self.lexer.set_prev_indent(None)
        self.assertIsNone(self.lexer.prev_indent)
        token = self.lexer.get_next_token()
        self.assertIsInstance(token, parser.LIndent)
        self.assertEqual(token.length, 0)
        with self.assertRaises(OverflowError):
            self.lexer.set_prev_indent(-1)

    def test_match_line(self):
        line = "only test"
        tokens = list(self.lexer.match_line(line, 0))
        self.assertEqual(len(tokens), 1)
        self.assertIsInstance(tokens[0], parser.LOnly)
        tokens = list(self.lexer.match_line(line, 0))
        self.assertEqual(len(tokens), 1)
        self.assertIsInstance(tokens[0], parser.LIdentifier)

        for rest_as_string in (False, True):
            for position in (2, sys.maxsize * 2 + 1):
                lexer = parser.Lexer(content="")
                lexer.rest_as_string = rest_as_string
                with self.assertRaisesRegex(parser.LexerError, "out of bounds"):
                    lexer.match_line("é", position)
        self.lexer.pos = sys.maxsize * 2 + 1
        with self.assertRaisesRegex(parser.LexerError, "out of bounds"):
            self.lexer.match_line(line, 0)

        lexer = parser.Lexer(content="")
        with self.assertRaisesRegex(parser.LexerError, "Unterminated quoted string"):
            lexer.match_line('"unclosed', 0)

    def test_get_next_token(self):
        next = self.lexer.get_next_token
        token = next()
        self.assertIsInstance(token, parser.LIndent)
        token = next()
        self.assertIsInstance(token, parser.LVariants)
        token = next()
        self.assertIsInstance(token, parser.LColon)
        token = next()
        self.assertIsInstance(token, parser.LWhite)
        self.assertEqual(token.string, " ")
        token = next()
        self.assertIsInstance(token, parser.LIdentifier)
        self.assertEqual(token.string, "test")

    def test_get_until(self):
        tokens = list(self.lexer.get_until([]))
        self.assertIsInstance(tokens[0], parser.LIndent)
        self.assertIsInstance(tokens[1], parser.LVariants)
        self.assertIsInstance(tokens[2], parser.LColon)
        self.assertIsInstance(tokens[3], parser.LWhite)
        self.assertIsInstance(tokens[4], parser.LIdentifier)
        self.assertIsInstance(tokens[5], parser.LEndL)

    def test_get_until_custom(self):
        tokens = self.lexer.get_until([parser.Tokens.default("only")])
        self.assertIsInstance(tokens[0], parser.LIndent)
        self.assertIsInstance(tokens[1], parser.LVariants)
        self.assertIsInstance(tokens[2], parser.LColon)
        self.assertIsInstance(tokens[3], parser.LWhite)
        self.assertIsInstance(tokens[4], parser.LIdentifier)
        self.assertIsInstance(tokens[5], parser.LEndL)
        self.assertIsInstance(tokens[6], parser.LIndent)
        self.assertIsInstance(tokens[7], parser.LOnly)

    def test_flush_until(self):
        self.lexer.flush_until([parser.Tokens.default("only")])
        token = self.lexer.get_next_token()
        self.assertIsInstance(token, parser.LIdentifier)
        self.assertEqual(token.string, "test")

    def test_get_until_check(self):
        tokens = self.lexer.get_until(
            [parser.Tokens.default("only")],
            [
                parser.Tokens.default("indent"),
                parser.Tokens.default("variants"),
                parser.Tokens.default(":"),
                parser.Tokens.default("WhiteSpace"),
                parser.Tokens.default("Identifier"),
                parser.Tokens.default("endl"),
            ],
        )
        self.assertIsInstance(tokens[0], parser.LIndent)
        self.assertIsInstance(tokens[1], parser.LVariants)
        self.assertIsInstance(tokens[2], parser.LColon)
        self.assertIsInstance(tokens[3], parser.LWhite)
        self.assertIsInstance(tokens[4], parser.LIdentifier)
        self.assertIsInstance(tokens[5], parser.LEndL)
        self.assertIsInstance(tokens[6], parser.LIndent)
        self.assertIsInstance(tokens[7], parser.LOnly)

        # payloads are irrelevant and only token types matter here
        lexer = parser.Lexer(content="value")
        tokens = lexer.get_until([parser.LIdentifier("other")], [parser.LIndent(42)])
        self.assertEqual(tokens[-1].string, "value")

        with self.assertRaises(parser.LexerError):
            self.lexer.get_until(
                [parser.Tokens.default("only")],
                [parser.Tokens.default(":")],
            )

    def test_get_until_no_white(self):
        tokens = self.lexer.get_until([parser.Tokens.default("only")], no_white=True)
        self.assertIsInstance(tokens[0], parser.LIndent)
        self.assertIsInstance(tokens[1], parser.LVariants)
        self.assertIsInstance(tokens[2], parser.LColon)
        self.assertIsInstance(tokens[3], parser.LIdentifier)
        self.assertIsInstance(tokens[4], parser.LEndL)
        self.assertIsInstance(tokens[5], parser.LIndent)
        self.assertIsInstance(tokens[6], parser.LOnly)

    def test_get_rest_line(self):
        tokens = self.lexer.get_rest_line()
        self.assertIsInstance(tokens[0], parser.LIndent)
        self.assertIsInstance(tokens[1], parser.LVariants)
        self.assertIsInstance(tokens[2], parser.LColon)
        self.assertIsInstance(tokens[3], parser.LWhite)

    def test_get_rest_line_no_white(self):
        tokens = self.lexer.get_rest_line(no_white=True)
        self.assertIsInstance(tokens[0], parser.LIndent)
        self.assertIsInstance(tokens[1], parser.LVariants)
        self.assertIsInstance(tokens[2], parser.LColon)
        # no white space token here
        self.assertIsInstance(tokens[3], parser.LIdentifier)

    def test_get_rest_line_as_string_token(self):
        self.lexer.get_next_token()  # indent
        self.lexer.get_next_token()  # variant
        self.lexer.get_next_token()  # colon
        token = self.lexer.get_rest_line_as_string_token()
        self.assertIsInstance(token, parser.LString)
        self.assertEqual(token.string, "test")

        # only compatible line endings are possible
        with self.assertRaises(parser.LexerError):
            self.lexer.get_rest_line_as_string_token()

    def test_get_next_token_check(self):
        token = self.lexer.get_next_token([parser.LIndent(42)])
        self.assertIsInstance(token, parser.LIndent)

        with self.assertRaises(parser.LexerError):
            self.lexer.get_next_token([parser.Tokens.default("indent")])

    def test_get_next_token_check_nw(self):
        token = self.lexer.get_next_token([parser.Tokens.default("indent")], no_white=True)
        self.assertIsInstance(token, parser.LIndent)

        self.lexer.get_next_token([parser.Tokens.default("variants")], no_white=True)
        self.lexer.get_next_token([parser.Tokens.default(":")], no_white=True)
        # no white space token here
        self.lexer.get_next_token([parser.Tokens.default("Identifier")], no_white=True)
        self.lexer.get_next_token([parser.Tokens.default("endl")], no_white=True)

    def test_check_token(self):
        token = parser.LIdentifier("test")
        self.lexer.check_token(token, [parser.Tokens.default("Identifier")])
        self.lexer.check_token(token, [parser.LIdentifier("other")])
        self.lexer.check_token(parser.LEndBlock(None), [parser.LEndBlock(42)])
        self.lexer.check_token(parser.LSet("key", "value"), [parser.LSet("other", "different")])
        self.lexer.set_next_line("key = value", 0, sys.maxsize + 1)
        self.lexer.get_until([parser.Tokens.default("endl")])
        self.assertEqual(self.lexer.linenum, sys.maxsize + 1)
        with self.assertRaisesRegex(parser.LexerError, f"<string>:{sys.maxsize + 1}"):
            self.lexer.check_token(token, [parser.Tokens.default("indent")])
        self.lexer.flush_until([parser.Tokens.default("endb")])
        self.assertIsNone(self.lexer.linenum)
        with self.assertRaisesRegex(parser.LexerError, "<string>:unknown"):
            self.lexer.check_token(token, [parser.Tokens.default("indent")])
        with self.assertRaises(OverflowError):
            self.lexer.linenum = -1


class ParserTest(unittest.TestCase):

    def setUp(self):
        self.parser = parser.Parser()
        self.maxDiff = None

    def test_initialization(self):
        self.assertIsInstance(self.parser.node, parser.Node)
        self.assertFalse(self.parser.debug)
        self.assertFalse(self.parser.defaults)
        self.assertEqual(self.parser.expand_defaults, [])
        self.assertIsNone(self.parser.filename)

    def test_input_report(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = os.path.join(directory, "base.cfg")
            with open(filename, "w") as handle:
                handle.write("value = file\n")
            parsed = parser.Parser(filename)
        parsed.parse_str("value = string\nextra = retained\n")
        parsed.parse_dict({"value": "dictionary"})
        self.assertEqual(
            str(parsed),
            "Parsing parameters with the following configuration:\n"
            f"\tParsed file:\n\t\t{filename}\n"
            "\tParsed string:\n\t\tvalue = string\n\t\textra = retained\n"
            "\tParsed dictionary:\n\t\tvalue = dictionary\n",
        )

    def test_iter_params(self):
        self.parser.parse_str("variants:\n    - a:\n    - b:\n")
        self.assertEqual(
            list(self.parser.iter_params()), list(self.parser.get_dicts_gen())
        )

    def test_get_params(self):
        self.parser.parse_str("variants:\n    - a:\n    - b:\n")
        self.assertIs(type(self.parser.get_params()), dict)
        self.assertEqual(self.parser.get_params()["name"], "a")
        self.assertEqual(self.parser.get_params(dict_index=1)["name"], "b")
        for dict_index in (-1, 2):
            with self.subTest(dict_index=dict_index):
                with self.assertRaises(ValueError):
                    self.parser.get_params(dict_index=dict_index)
        selected = self.parser.get_params()
        selected["extra"] = "detached"
        self.assertNotIn("extra", self.parser.get_params())

    def test_get_params_single_traversal(self):
        self.parser.parse_str("variants:\n    - a:\n    - b:\n")
        for verbose in (False, True):
            with self.subTest(verbose=verbose), redirect_stdout(StringIO()):
                with mock.patch.object(
                    parser.Parser, "get_dicts_gen", autospec=True,
                    side_effect=parser.Parser.get_dicts_gen,
                ) as get_dicts:
                    params = self.parser.get_params(dict_index=1, verbose=verbose)
                self.assertEqual(params["name"], "b")
                get_dicts.assert_called_once()

    def test_params_empty_product(self):
        empty = parser.Parser()
        self.parser.parse_str("variants:\n    - a:\nonly missing\n")
        for parsed in (empty, self.parser):
            self.assertEqual(list(parsed.get_dicts_gen()), [])
            with self.assertRaises(parser.EmptyCartesianProduct):
                next(parsed.iter_params())
            for verbose in (False, True):
                for dict_index in (0, 1, -1):
                    with self.subTest(verbose=verbose, dict_index=dict_index):
                        with self.assertRaises(parser.EmptyCartesianProduct) as error:
                            parsed.get_params(dict_index=dict_index, verbose=verbose)
                        self.assertIn(str(parsed), str(error.exception))

    def test_get_params_verbose(self):
        self.parser.parse_str("variants:\n    - a:\n    - b:\n")
        output = StringIO()
        with redirect_stdout(output), self.assertLogs(parser.LOG, level="DEBUG") as logs:
            params = self.parser.get_params(dict_index=1, verbose=True)
        self.assertEqual(params["name"], "b")
        self.assertEqual(output.getvalue(), "dict    1:  a\ndict    2:  b\n")
        self.assertIn(str(self.parser), logs.output[0])

    def test_parsing_steps(self):
        """Record successful inputs in order, including the constructor."""
        self.assertEqual(self.parser.steps, ())
        with tempfile.TemporaryDirectory() as directory:
            included = os.path.join(directory, "included.cfg")
            filename = os.path.join(directory, "base.cfg")
            with open(included, "w") as handle:
                handle.write("variants:\n    - a:\n    - b:\n")
            with open(filename, "w") as handle:
                handle.write("include included.cfg\n")
            parsed = parser.Parser(filename)
        # Includes belong to the file step, not separate top-level calls.
        parsed.parse_str("value = initial\n")
        parsed.parse_dict({"value": "dictionary"})
        parsed.parse_str("only a")
        parsed.parse_str("no b")
        parsed.parse_dict({"value": "final"})
        self.assertEqual(parsed.steps, (
            ("file", filename),
            ("str", "value = initial\n"),
            ("dict", "value = dictionary\n"),
            ("str", "only a"),
            ("str", "no b"),
            ("dict", "value = final\n"),
        ))
        self.assertEqual(next(parsed.get_dicts_gen())["value"], "final")
        with self.assertRaises(AttributeError):
            parsed.steps = ()
        with self.assertRaises(TypeError):
            parsed.steps[0] = ("str", "value = replaced")

    def test_copy(self):
        """Copies share parsed state while options and further steps diverge."""
        class DerivedParser(parser.Parser):
            def __init__(self, filename, expand_defaults):
                super().__init__(filename, expand_defaults=expand_defaults)
                self.extra = "subclass state"

        options = ["base"]
        with tempfile.NamedTemporaryFile() as config:
            config.write(b"variants:\n    - a:\n    - b:\n")
            config.flush()
            base = DerivedParser(config.name, options)
        options.append("external")
        self.assertEqual(base.expand_defaults, ["base"])
        # Copying must preserve the subclass without running its constructor
        # or rereading the file, which has already been removed.
        left, right = copy.copy(base), copy.copy(base)
        for branch in (left, right):
            self.assertIsInstance(branch, DerivedParser)
            self.assertEqual(branch.extra, base.extra)
            self.assertEqual(branch.filename, base.filename)
            self.assertIs(branch.ast, base.ast)
            self.assertIs(branch.steps, base.steps)
        left.expand_defaults.append("left")
        self.assertEqual(base.expand_defaults, ["base"])
        self.assertEqual(right.expand_defaults, ["base"])
        left.parse_str("only a")
        right.parse_str("only b")
        self.assertEqual(left.steps, base.steps + (("str", "only a"),))
        self.assertEqual(right.steps, base.steps + (("str", "only b"),))
        self.assertEqual([d["name"] for d in base.get_dicts_gen()], ["a", "b"])
        self.assertEqual([d["name"] for d in left.get_dicts_gen()], ["a"])
        self.assertEqual([d["name"] for d in right.get_dicts_gen()], ["b"])

    def test_failed_parse_preserves_steps(self):
        """A failed extension leaves the snapshot, history and filename intact."""
        with tempfile.NamedTemporaryFile() as config:
            config.write(b"value = original\n")
            config.flush()
            parsed = parser.Parser(config.name)
        snapshot, steps, filename = parsed.ast, parsed.steps, parsed.filename
        invalid = "value = changed\nbroken ?! value\n"
        with tempfile.NamedTemporaryFile() as config:
            config.write(invalid.encode())
            config.flush()
            calls = (
                (parsed.parse_dict, {"value": "changed\nbroken ?! value"}),
                (parsed.parse_str, invalid),
                (parsed.parse_file, config.name),
            )
            for parse, content in calls:
                with self.subTest(parse=parse.__name__):
                    with self.assertRaises(parser.ParserError):
                        parse(content)
                    self.assertIs(parsed.ast, snapshot)
                    self.assertIs(parsed.steps, steps)
                    self.assertEqual(parsed.filename, filename)
                    self.assertEqual(next(parsed.get_dicts_gen())["value"], "original")

    def test_parse_dict(self):
        """Dictionary assignments override earlier inputs and preserve their order."""
        with tempfile.NamedTemporaryFile(mode="w") as config:
            config.write("value = file\nfile_only = retained\n")
            config.flush()
            parsed = parser.Parser(config.name)
        parsed.parse_str("value = string\nstring_only = retained\n")
        parameters = {
            "value": "dictionary",
            "reference": "${value}",
            "quoted": "'hello world'",
            "equals": "a=b",
            "empty": "",
        }
        parsed.parse_dict(parameters)
        parameters["value"] = "changed"
        parameters["later"] = "unparsed"
        result = next(parsed.get_dicts_gen())
        self.assertEqual(result["value"], "dictionary")
        self.assertEqual(result["reference"], "dictionary")
        self.assertEqual(result["quoted"], "hello world")
        self.assertEqual(result["equals"], "a=b")
        self.assertEqual(result["empty"], "")
        self.assertEqual(result["file_only"], "retained")
        self.assertEqual(result["string_only"], "retained")
        self.assertNotIn("later", result)
        self.assertEqual(parsed.filename, config.name)
        self.assertEqual(parsed.steps[-1], (
            "dict",
            "value = dictionary\nreference = ${value}\nquoted = 'hello world'\n"
            "equals = a=b\nempty = \n",
        ))

    def test_parse_str(self):
        test_string = "variants:\n  - test:\n"
        self.parser.parse_str(test_string)
        self.assertEqual(self.parser.node.name, [])
        self.assertEqual(self.parser.node.get_content(), [])
        self.assertEqual(len(self.parser.node.get_children()), 1)
        self.assertEqual(self.parser.node.get_children()[0].name,
                         [parser.Label("test")])
        for content_stage in self.parser.node.get_children()[0].get_content():
            self.assertEqual(content_stage[0], "<string>")
        self.assertIsNone(self.parser.filename)

    def test_parse_file(self):
        with tempfile.NamedTemporaryFile() as temp_file:
            temp_file.write(b"variants:\n  - test:\n")
            temp_file.flush()
            temp_file_name = temp_file.name
            self.parser.parse_file(temp_file_name)
        self.assertEqual(self.parser.node.name, [])
        self.assertEqual(self.parser.node.get_content(), [])
        self.assertEqual(len(self.parser.node.get_children()), 1)
        self.assertEqual(self.parser.node.get_children()[0].name,
                         [parser.Label("test")])
        for c in self.parser.node.get_children()[0].get_content():
            self.assertEqual(c[0], temp_file_name)
        self.assertEqual(self.parser.filename, temp_file_name)

    def test_parse_dict_snapshot_isolation(self):
        """Dictionary parsing leaves copies and active iterators unchanged."""
        self.parser.parse_str("variants:\n    - a:\n    - b:\nvalue = original\n")
        branch = copy.copy(self.parser)
        expected = list(self.parser.get_dicts_gen())
        active = self.parser.get_dicts_gen()
        self.assertEqual(next(active), expected[0])
        self.parser.parse_dict({"value": "changed"})
        self.assertEqual(list(active), expected[1:])
        self.assertEqual(list(branch.get_dicts_gen()), expected)
        self.assertTrue(all(d["value"] == "changed" for d in self.parser.get_dicts_gen()))
        self.assertNotEqual(self.parser.steps, branch.steps)

    def test_dictionary_lexer_matches_string_input(self):
        """Dictionary lines share string lexing, including multiline values."""
        cases = (
            {"value": "'hello world'", "reference": "${value}", "equals": "a=b"},
            {"value": "tabs\tand spaces  \r\n# comment\n\n// comment", "next": "ok"},
            {"value": "start\nvariants:\n    - a:\n    - b:\n", "next": "ok"},
            {"value": "first\n\n# comment\nbroken ?! value", "next": "unused"},
            {"first": "ok\n\n", "second": "next\ninvalid ?! syntax"},
            {"quoted": "'unterminated", "next": "unused"},
        )
        for parameters in cases:
            with self.subTest(parameters=parameters):
                text = "".join("%s = %s\n" % item for item in parameters.items())
                expected = parser.Parser(cache=False)
                try:
                    expected.parse_str(text)
                except (parser.ParserError, parser.LexerError, UnicodeError) as error:
                    actual = parser.Parser(cache=False)
                    with self.assertRaises(type(error)) as caught:
                        actual.parse_dict(parameters)
                    self.assertEqual(str(caught.exception), str(error))
                    self.assertEqual(actual.steps, ())
                else:
                    actual = parser.Parser(cache=False)
                    actual.parse_dict(parameters)
                    self.assertEqual(
                        list(actual.get_dicts_gen()), list(expected.get_dicts_gen())
                    )
        with self.assertRaises(UnicodeEncodeError):
            parser.Parser(cache=False).parse_dict({"surrogate": "\ud800"})

    def test_parse_empty_dict(self):
        """Empty dictionaries are successful steps that leave parameters unchanged."""
        self.parser.parse_dict({})
        self.assertEqual(self.parser.steps, (("dict", ""),))
        self.assertEqual(list(self.parser.get_dicts_gen()), [])
        self.parser.parse_dict({"value": "original"})
        expected = list(self.parser.get_dicts_gen())
        self.parser.parse_dict({})
        self.assertEqual(list(self.parser.get_dicts_gen()), expected)
        self.assertEqual(self.parser.steps[-1], ("dict", ""))

    def test_get_dicts_gen(self):
        self.parser.parse_str("variants:\n  - test:\n    key = value\n")
        dicts = list(self.parser.get_dicts_gen())
        self.assertEqual(len(dicts), 1)
        self.assertEqual(dicts[0]["name"], "test")
        self.assertEqual(dicts[0]["_name_map_file"]["<string>"], "test")
        self.assertEqual(dicts[0]["key"], "value")

    def test_get_dicts_gen_failed(self):
        """Failed filters return no dictionary and node is never affected."""
        self.parser.parse_str("variants:\n  - test1:\n    key1 = value1\nonly test2\n")
        node_id = self.parser.node.id
        before = self.parser.node.dump(0, True)
        with self.assertRaises(StopIteration):
            next(self.parser.get_dicts_gen())
        self.assertEqual(self.parser.node.id, node_id)
        self.assertEqual(self.parser.node.dump(0, True), before)

        self.parser.parse_str("""
            k1 = v0
            k2 = v0
            ka = v0
            kb = v0
            variants:
                - test1:
                    k1 = v1
                - test2:
                    k2 = v2
            variants:
                - a:
                    ka = va
                - b:
                    kb = vb
                    only test1
            no test1 test2
        """)
        with self.assertRaises(StopIteration):
            next(self.parser.get_dicts_gen())

    def _compare_parser_dictionaries(self, parser: parser.Parser, reference: dict[str, str]) -> None:
        """Check if the parser dictionaries match reference ones."""
        result = list(parser.get_dicts_gen())
        # as the dictionary list is very large, test each item individually:
        self.assertEqual(len(result), len(reference))
        for resdict, refdict in zip(result, reference):
            # checking the dict name first should make some errors more visible
            self.assertEqual(resdict.get('name'), refdict.get('name'))
            self.assertEqual(resdict, refdict)

    def _compare_config_dump(self, config: str, dump: str) -> None:
        """Check if the parsed dictionaries from a config match dumped ones."""
        configpath = os.path.join(testdatadir, config)
        dumppath = os.path.join(testdatadir, dump)

        with gzip.open(dumppath, 'rt') if dumppath.endswith('.gz') else open(dumppath, 'r') as df:
            # we could have used pickle, but repr()-based dumps are easier to
            # generate, debug, and edit
            dumpdata = eval(df.read())

        p = parser.Parser(configpath)
        self._compare_parser_dictionaries(p, dumpdata)

    def _compare_string_config(self, string: str, reference: dict[str, str], defaults: bool = False) -> None:
        """Check if the parsed dictionaries from a string match reference ones."""
        p = parser.Parser(defaults=defaults)
        p.parse_str(string)
        self._compare_parser_dictionaries(p, reference)

    def test_variants_simple(self):
        self._compare_string_config("""
            c = abc
            x = vc
            variants:
                - a:
                    x = va
                - b:
                    x = vb
            """,
            [
                {'_name_map_file': {'<string>': 'a'},
                 '_short_name_map_file': {'<string>': 'a'},
                 'c': 'abc',
                 'dep': [],
                 'name': 'a',
                 'shortname': 'a',
                 'x': 'va'},
                {'_name_map_file': {'<string>': 'b'},
                 '_short_name_map_file': {'<string>': 'b'},
                 'c': 'abc',
                 'dep': [],
                 'name': 'b',
                 'shortname': 'b',
                 'x': 'vb'},
            ])

    def test_variants_product(self):
        self._compare_string_config("""
            c = abc
            x = vc
            y = w3
            variants:
                - a:
                    x = va
                - b:
                    x = vb
            variants:
                - 1:
                    y = w1
                - 2:
                    y = w2
            """,
            [
                {'_name_map_file': {'<string>': '1.a'},
                 '_short_name_map_file': {'<string>': '1.a'},
                 'c': 'abc',
                 'dep': [],
                 'name': '1.a',
                 'shortname': '1.a',
                 'x': 'va',
                 'y': 'w1'},
                {'_name_map_file': {'<string>': '1.b'},
                 '_short_name_map_file': {'<string>': '1.b'},
                'c': 'abc',
                 'dep': [],
                 'name': '1.b',
                 'shortname': '1.b',
                 'x': 'vb',
                 'y': 'w1'},
                {'_name_map_file': {'<string>': '2.a'},
                 '_short_name_map_file': {'<string>': '2.a'},
                 'c': 'abc',
                 'dep': [],
                 'name': '2.a',
                 'shortname': '2.a',
                 'x': 'va',
                 'y': 'w2'},
                {'_name_map_file': {'<string>': '2.b'},
                '_short_name_map_file': {'<string>': '2.b'},
                 'c': 'abc',
                 'dep': [],
                 'name': '2.b',
                 'shortname': '2.b',
                 'x': 'vb',
                 'y': 'w2'},
            ])

    def test_filter_mixing(self):
        self._compare_string_config("""
            variants:
                - unknown_qemu:
                - rhel64:
            only unknown_qemu
            variants:
                - kvm:
                - nokvm:
            variants:
                - testA:
                    nokvm:
                        no unknown_qemu
                - testB:
            """,
            [
                {'_name_map_file': {'<string>': 'testA.kvm.unknown_qemu'},
                 '_short_name_map_file': {'<string>': 'testA.kvm.unknown_qemu'},
                 'dep': [],
                 'name': 'testA.kvm.unknown_qemu',
                 'shortname': 'testA.kvm.unknown_qemu'},
                {'_name_map_file': {'<string>': 'testB.kvm.unknown_qemu'},
                 '_short_name_map_file': {'<string>': 'testB.kvm.unknown_qemu'},
                 'dep': [],
                 'name': 'testB.kvm.unknown_qemu',
                 'shortname': 'testB.kvm.unknown_qemu'},
                {'_name_map_file': {'<string>': 'testB.nokvm.unknown_qemu'},
                 '_short_name_map_file': {'<string>': 'testB.nokvm.unknown_qemu'},
                 'dep': [],
                 'name': 'testB.nokvm.unknown_qemu',
                 'shortname': 'testB.nokvm.unknown_qemu'},
            ])

    def test_named_variants(self):
        self._compare_string_config("""
            variants tests: # All tests in configuration
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"

            variants virt_system:
              - @linux:
              - windows:

            variants host_os:
              - linux:
                   image = linux
              - windows:
                   image = windows

            only (host_os=linux)
            """,
            [
                {'_name_map_file': {'<string>': '(host_os=linux).(virt_system=linux).(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'linux.linux.wait.long'},
                 'dep': [],
                 'host_os': 'linux',
                 'image': 'linux',
                 'name': '(host_os=linux).(virt_system=linux).(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'linux.wait.long',
                 'tests': 'wait',
                 'time': 'short_time',
                 'virt_system': 'linux'},
                {'_name_map_file': {'<string>': '(host_os=linux).(virt_system=linux).(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'linux.linux.wait.short'},
                 'dep': ['(host_os=linux).(virt_system=linux).(tests=wait).long'],
                 'host_os': 'linux',
                 'image': 'linux',
                 'name': '(host_os=linux).(virt_system=linux).(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'linux.wait.short',
                 'tests': 'wait',
                 'time': 'long_time',
                 'virt_system': 'linux'},
                {'_name_map_file': {'<string>': '(host_os=linux).(virt_system=linux).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'linux.linux.test2'},
                 'dep': [],
                 'host_os': 'linux',
                 'image': 'linux',
                 'name': '(host_os=linux).(virt_system=linux).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'linux.test2',
                 'tests': 'test2',
                 'virt_system': 'linux'},
                {'_name_map_file': {'<string>': '(host_os=linux).(virt_system=windows).(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'linux.windows.wait.long'},
                 'dep': [],
                 'host_os': 'linux',
                 'image': 'linux',
                 'name': '(host_os=linux).(virt_system=windows).(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'linux.windows.wait.long',
                 'tests': 'wait',
                 'time': 'short_time',
                 'virt_system': 'windows'},
                {'_name_map_file': {'<string>': '(host_os=linux).(virt_system=windows).(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'linux.windows.wait.short'},
                 'dep': ['(host_os=linux).(virt_system=windows).(tests=wait).long'],
                 'host_os': 'linux',
                 'image': 'linux',
                 'name': '(host_os=linux).(virt_system=windows).(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'linux.windows.wait.short',
                 'tests': 'wait',
                 'time': 'long_time',
                 'virt_system': 'windows'},
                {'_name_map_file': {'<string>': '(host_os=linux).(virt_system=windows).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'linux.windows.test2'},
                 'dep': [],
                 'host_os': 'linux',
                 'image': 'linux',
                 'name': '(host_os=linux).(virt_system=windows).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'linux.windows.test2',
                 'tests': 'test2',
                 'virt_system': 'windows'},
            ])

    def test_variant_defaults(self):
        self._compare_string_config("""
            variants tests:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"

            variants virt_system [ default=linux ]:
              - linux:
              - @windows:

            variants host_os:
              - linux:
                   image = linux
              - @windows:
                   image = windows
            """,
            [
                {'_name_map_file': {'<string>': '(host_os=windows).(virt_system=linux).(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'windows.linux.wait.long'},
                 'dep': [],
                 'host_os': 'windows',
                 'image': 'windows',
                 'name': '(host_os=windows).(virt_system=linux).(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'wait.long',
                 'tests': 'wait',
                 'time': 'short_time',
                 'virt_system': 'linux'},
                {'_name_map_file': {'<string>': '(host_os=windows).(virt_system=linux).(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'windows.linux.wait.short'},
                 'dep': ['(host_os=windows).(virt_system=linux).(tests=wait).long'],
                 'host_os': 'windows',
                 'image': 'windows',
                 'name': '(host_os=windows).(virt_system=linux).(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'wait.short',
                 'tests': 'wait',
                 'time': 'long_time',
                 'virt_system': 'linux'},
                {'_name_map_file': {'<string>': '(host_os=windows).(virt_system=linux).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'windows.linux.test2'},
                 'dep': [],
                 'host_os': 'windows',
                 'image': 'windows',
                 'name': '(host_os=windows).(virt_system=linux).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'test2',
                 'tests': 'test2',
                 'virt_system': 'linux'},
            ],
            True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                variants tests [default=system2]:
                  - system1:
                """,
                          [],
                          True)

    def test_variant_defaults_expansion(self):
        config = """
            variants guest_os [default=linux]:
              - linux:
              - windows:
            variants host_os:
              - linux:
              - @windows:
        """
        all_systems = ["linux", "windows"]
        cases = [
            (False, ["host_os"], all_systems, all_systems),
            (True, ["guest_os"], ["windows"], all_systems),
            (True, ["host_os"], all_systems, ["linux"]),
            (True, ["guest_os", "host_os"], all_systems, all_systems),
            (True, ["missing"], ["windows"], ["linux"]),
        ]
        with tempfile.NamedTemporaryFile(mode="w") as temp_file:
            temp_file.write(config)
            temp_file.flush()
            for from_file in (False, True):
                for defaults, expand_defaults, hosts, guests in cases:
                    with self.subTest(from_file=from_file, defaults=defaults,
                                      expand_defaults=expand_defaults):
                        p = parser.Parser(defaults=defaults, expand_defaults=expand_defaults)
                        if from_file:
                            p.parse_file(temp_file.name)
                        else:
                            p.parse_str(config)
                        self.assertEqual(
                            [(d["host_os"], d["guest_os"]) for d in p.get_dicts_gen()],
                            [(host, guest) for host in hosts for guest in guests],
                        )

    def test_variant_defaults_expansion_nested_join(self):
        config = """
            variants guest_os [default=linux]:
              - linux:
              - windows:
            variants:
              - client:
              - server:
                  variants mode:
                    - @fast:
                    - slow:
            join client server
        """
        all_systems = ["linux", "windows"]
        all_modes = ["fast", "slow"]
        cases = [
            ([], ["linux"], ["fast"]),
            (["guest_os"], all_systems, ["fast"]),
            (["mode"], ["linux"], all_modes),
            (["guest_os", "mode"], all_systems, all_modes),
        ]
        for expand_defaults, systems, modes in cases:
            with self.subTest(expand_defaults=expand_defaults):
                p = parser.Parser(defaults=True, expand_defaults=expand_defaults)
                p.parse_str(config)
                self.assertEqual(
                    [d["name"] for d in p.get_dicts_gen()],
                    [f"client.(guest_os={client}).server.(mode={mode}).(guest_os={server})"
                     for client in systems for mode in modes for server in systems],
                )

    def test_del(self):
        self._compare_string_config("""
            variants tests:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"
            """,
            [
                {'_name_map_file': {'<string>': '(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'wait.long'},
                 'dep': [],
                 'name': '(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'wait.long',
                 'tests': 'wait',
                 'time': 'short_time'},
                {'_name_map_file': {'<string>': '(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'wait.short'},
                 'dep': ['(tests=wait).long'],
                 'name': '(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'wait.short',
                 'tests': 'wait',
                 'time': 'long_time'},
                {'_name_map_file': {'<string>': '(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'test2'},
                 'dep': [],
                 'name': '(tests=test2)',
                 'run': 'test1',
                 'shortname': 'test2',
                 'tests': 'test2'},
            ],
            True)

        self._compare_string_config("""
            variants tests:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"

            del time
            """,
            [
                {'_name_map_file': {'<string>': '(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'wait.long'},
                 'dep': [],
                 'name': '(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'wait.long',
                 'tests': 'wait'},
                {'_name_map_file': {'<string>': '(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'wait.short'},
                 'dep': ['(tests=wait).long'],
                 'name': '(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'wait.short',
                 'tests': 'wait'},
                {'_name_map_file': {'<string>': '(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'test2'},
                 'dep': [],
                 'name': '(tests=test2)',
                 'run': 'test1',
                 'shortname': 'test2',
                 'tests': 'test2'},
            ],
            True)

    def test_suffix_join_del(self):
        self._compare_string_config("""
            variants:
                - x:
                  foo = x
                  suffix _x
                - y:
                  foo = y
                  suffix _y
                - z:
                  foo = z
            variants:
                - control_group:
                - del_raw:
                    del foo
                - del_suffix:
                    del foo_x
                - control_group_xy:
                    join x y
                - del_raw_xy:
                    join x y
                    del foo
                # TODO: the regex matching for the del operator does not work
                #- del_regex:
                #    del foo(_.*)?
                - del_suffix_xy:
                    join x y
                    del foo_x
                - control_group_xz:
                    join x z
                - del_raw_xz:
                    join x z
                    del foo
                - del_suffix_xz:
                    join x z
                    del foo_x
            """,
            [
                {'_name_map_file': {'<string>': 'control_group.x'},
                 '_short_name_map_file': {'<string>': 'control_group.x'},
                 'dep': [],
                 'name': 'control_group.x',
                 'shortname': 'control_group.x',
                 'foo': 'x'},
                {'_name_map_file': {'<string>': 'control_group.y'},
                 '_short_name_map_file': {'<string>': 'control_group.y'},
                 'dep': [],
                 'name': 'control_group.y',
                 'shortname': 'control_group.y',
                 'foo': 'y'},
                {'_name_map_file': {'<string>': 'control_group.z'},
                 '_short_name_map_file': {'<string>': 'control_group.z'},
                 'dep': [],
                 'name': 'control_group.z',
                 'shortname': 'control_group.z',
                 'foo': 'z'},
                {'_name_map_file': {'<string>': 'del_raw.x'},
                 '_short_name_map_file': {'<string>': 'del_raw.x'},
                 'dep': [],
                 'name': 'del_raw.x',
                 'shortname': 'del_raw.x',
                 'foo': 'x'},
                {'_name_map_file': {'<string>': 'del_raw.y'},
                 '_short_name_map_file': {'<string>': 'del_raw.y'},
                 'dep': [],
                 'name': 'del_raw.y',
                 'shortname': 'del_raw.y',
                 'foo': 'y'},
                {'_name_map_file': {'<string>': 'del_raw.z'},
                 '_short_name_map_file': {'<string>': 'del_raw.z'},
                 'dep': [],
                 'name': 'del_raw.z',
                 'shortname': 'del_raw.z'},
                {'_name_map_file': {'<string>': 'del_suffix.x'},
                 '_short_name_map_file': {'<string>': 'del_suffix.x'},
                 'dep': [],
                 'name': 'del_suffix.x',
                 'shortname': 'del_suffix.x'},
                {'_name_map_file': {'<string>': 'del_suffix.y'},
                 '_short_name_map_file': {'<string>': 'del_suffix.y'},
                 'dep': [],
                 'name': 'del_suffix.y',
                 'shortname': 'del_suffix.y',
                 'foo': 'y'},
                {'_name_map_file': {'<string>': 'del_suffix.z'},
                 '_short_name_map_file': {'<string>': 'del_suffix.z'},
                 'dep': [],
                 'name': 'del_suffix.z',
                 'shortname': 'del_suffix.z',
                 'foo': 'z'},
                {'_name_map_file': {'<string>': 'control_group_xy.y'},
                 '_short_name_map_file': {'<string>': 'control_group_xy.y'},
                 'dep': [],
                 'name': 'control_group_xy.x.y',
                 'shortname': 'control_group_xy.x.y',
                 'foo_x': 'x',
                 'foo_y': 'y'},
                {'_name_map_file': {'<string>': 'del_raw_xy.y'},
                 '_short_name_map_file': {'<string>': 'del_raw_xy.y'},
                 'dep': [],
                 'name': 'del_raw_xy.x.y',
                 'shortname': 'del_raw_xy.x.y',
                 'foo_x': 'x',
                 'foo_y': 'y'},
                {'_name_map_file': {'<string>': 'del_suffix_xy.y'},
                 '_short_name_map_file': {'<string>': 'del_suffix_xy.y'},
                 'dep': [],
                 'name': 'del_suffix_xy.x.y',
                 'shortname': 'del_suffix_xy.x.y',
                 'foo': 'y'},
                {'_name_map_file': {'<string>': 'control_group_xz.z'},
                 '_short_name_map_file': {'<string>': 'control_group_xz.z'},
                 'dep': [],
                 'name': 'control_group_xz.x.z',
                 'shortname': 'control_group_xz.x.z',
                 'foo': 'z',
                 'foo_x': 'x'},
                {'_name_map_file': {'<string>': 'del_raw_xz.z'},
                 '_short_name_map_file': {'<string>': 'del_raw_xz.z'},
                 'dep': [],
                 'name': 'del_raw_xz.x.z',
                 'shortname': 'del_raw_xz.x.z',
                 'foo': 'x'},
                {'_name_map_file': {'<string>': 'del_suffix_xz.z'},
                 '_short_name_map_file': {'<string>': 'del_suffix_xz.z'},
                 'dep': [],
                 'name': 'del_suffix_xz.x.z',
                 'shortname': 'del_suffix_xz.x.z',
                 'foo': 'z'},
            ],
            True)

        self._compare_string_config("""
            variants tests:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"

            del time
            """,
            [
                {'_name_map_file': {'<string>': '(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'wait.long'},
                 'dep': [],
                 'name': '(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'wait.long',
                 'tests': 'wait'},
                {'_name_map_file': {'<string>': '(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'wait.short'},
                 'dep': ['(tests=wait).long'],
                 'name': '(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'wait.short',
                 'tests': 'wait'},
                {'_name_map_file': {'<string>': '(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'test2'},
                 'dep': [],
                 'name': '(tests=test2)',
                 'run': 'test1',
                 'shortname': 'test2',
                 'tests': 'test2'},
            ],
            True)

    def test_missing_include(self):
        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                include xxxxxxxxx/xxxxxxxxxxx
                """,
                          [],
                          True)

    def test_variable_assignment(self):
        self._compare_string_config("""
            variants tests:
              -system1:
                    var = 1
                    var = 2
                    var += a
                    var <= b
                    system = 2
                    random = 1
                    t_s = 0
                    variable-name-with-dashes = sampletext
                    ddd = tests variant is ${tests}
                    dashes = show ${variable-name-with-dashes}
                    error = ${tests + str(int(system) + 3)}4
                    s.* ?= ${tests}ahoj4
                    s.* ?+= c
                    s.* ?<= d
                    r.*?=${tests}e
                    r.*?+=f
                    r.*?<=g
                    t(_.*)? ?= ${t_s}b1
                    t(_.*)? ?= b2(c=d)${t_s}
                    t(_.*)??=${t_s}b3
                    system2.allowed: s = t
                    system += 4
                    var += "test"
                    1st = 1
                    starts_with_number = index ${1st}
                    not_a_substitution = ${}
                    literal_single_quote = '
                    empty_single_quotes = ''
                    literal_double_quote = "
                    empty_double_quotes = ""
            """,
            [
                {'_name_map_file': {'<string>': '(tests=system1)'},
                 '_short_name_map_file': {'<string>': 'system1'},
                 'variable-name-with-dashes': 'sampletext',
                 'ddd': 'tests variant is system1',
                 'dashes': 'show sampletext',
                 'dep': [],
                 'error': '${tests + str(int(system) + 3)}4',
                 'name': '(tests=system1)',
                 'shortname': 'system1',
                 'system': 'dsystem1ahoj4c4',
                 'random': 'gsystem1ef',
                 't_s': 'b2(c=d)0b1b3',
                 'tests': 'system1',
                 'var': 'b2atest',
                 '1st': '1',
                 'starts_with_number': 'index 1',
                 'not_a_substitution': '${}',
                 'literal_single_quote': "'",
                 'empty_single_quotes': '',
                 'literal_double_quote': '"',
                 'empty_double_quotes': '',
                 },
            ],
            True)

    def test_variable_lazy_assignment(self):
        self._compare_string_config("""
            arg1 = ~balabala
            variants:
                - base_content:
                    foo = bar
                - empty_content:
            variants:
                - lazy_set:
                    foo ~= baz
                - lazy_set_with_substitution:
                    foo ~= ${arg1}
                - lazy_set_with_double_token:
                    foo ~= ~= foo
                - lazy_set_no_space:
                    foo~=food
                - dummy_set:
            foo ~= qux
            """,
            [
                {'_name_map_file': {'<string>': 'lazy_set.base_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set.base_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'bar',
                 'name': 'lazy_set.base_content',
                 'shortname': 'lazy_set.base_content'},
                {'_name_map_file': {'<string>': 'lazy_set.empty_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set.empty_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'baz',
                 'name': 'lazy_set.empty_content',
                 'shortname': 'lazy_set.empty_content'},
                {'_name_map_file': {'<string>': 'lazy_set_with_substitution.base_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set_with_substitution.base_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'bar',
                 'name': 'lazy_set_with_substitution.base_content',
                 'shortname': 'lazy_set_with_substitution.base_content'},
                {'_name_map_file': {'<string>': 'lazy_set_with_substitution.empty_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set_with_substitution.empty_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': '~balabala',
                 'name': 'lazy_set_with_substitution.empty_content',
                 'shortname': 'lazy_set_with_substitution.empty_content'},
                {'_name_map_file': {'<string>': 'lazy_set_with_double_token.base_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set_with_double_token.base_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'bar',
                 'name': 'lazy_set_with_double_token.base_content',
                 'shortname': 'lazy_set_with_double_token.base_content'},
                {'_name_map_file': {'<string>': 'lazy_set_with_double_token.empty_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set_with_double_token.empty_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': '~= foo',
                 'name': 'lazy_set_with_double_token.empty_content',
                 'shortname': 'lazy_set_with_double_token.empty_content'},
                {'_name_map_file': {'<string>': 'lazy_set_no_space.base_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set_no_space.base_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'bar',
                 'name': 'lazy_set_no_space.base_content',
                 'shortname': 'lazy_set_no_space.base_content'},
                {'_name_map_file': {'<string>': 'lazy_set_no_space.empty_content'},
                 '_short_name_map_file': {'<string>': 'lazy_set_no_space.empty_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'qux',
                 # TODO: wrong parsing
                 'foo': 'food',
                 'name': 'lazy_set_no_space.empty_content',
                 'shortname': 'lazy_set_no_space.empty_content'},
                {'_name_map_file': {'<string>': 'dummy_set.base_content'},
                 '_short_name_map_file': {'<string>': 'dummy_set.base_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'bar',
                 'name': 'dummy_set.base_content',
                 'shortname': 'dummy_set.base_content'},
                {'_name_map_file': {'<string>': 'dummy_set.empty_content'},
                 '_short_name_map_file': {'<string>': 'dummy_set.empty_content'},
                 'arg1': '~balabala',
                 'dep': [],
                 'foo': 'qux',
                 'name': 'dummy_set.empty_content',
                 'shortname': 'dummy_set.empty_content'},
            ],
            True)

    def test_condition(self):
        self._compare_string_config("""
            variants tests [meta1]:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"

            test2: bbb = aaaa
               aaa = 1
            """,
            [
                {'_name_map_file': {'<string>': '(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'wait.long'},
                 'dep': [],
                 'name': '(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'wait.long',
                 'tests': 'wait',
                 'time': 'short_time'},
                {'_name_map_file': {'<string>': '(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'wait.short'},
                 'dep': ['(tests=wait).long'],
                 'name': '(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'wait.short',
                 'tests': 'wait',
                 'time': 'long_time'},
                {'_name_map_file': {'<string>': '(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'test2'},
                 'aaa': '1',
                 'bbb': 'aaaa',
                 'dep': [],
                 'name': '(tests=test2)',
                 'run': 'test1',
                 'shortname': 'test2',
                 'tests': 'test2'},
            ],
            True)
        self._compare_string_config("""
            variants:
                - a:
                    foo = foo
                    c:
                        foo = bar
                - b:
                    foo = foob
            variants:
                - c:
                    bala = lalalala
                    a:
                       bala = balabala
                - d:
            """,
            [
                {'_name_map_file': {'<string>': 'c.a'},
                 '_short_name_map_file': {'<string>': 'c.a'},
                 'bala': 'balabala',
                 'dep': [],
                 'foo': 'bar',
                 'name': 'c.a',
                 'shortname': 'c.a'},
                {'_name_map_file': {'<string>': 'c.b'},
                 '_short_name_map_file': {'<string>': 'c.b'},
                 'bala': 'lalalala',
                 'dep': [],
                 'foo': 'foob',
                 'name': 'c.b',
                 'shortname': 'c.b'},
                {'_name_map_file': {'<string>': 'd.a'},
                 '_short_name_map_file': {'<string>': 'd.a'},
                 'dep': [],
                 'foo': 'foo',
                 'name': 'd.a',
                 'shortname': 'd.a'},
                {'_name_map_file': {'<string>': 'd.b'},
                 '_short_name_map_file': {'<string>': 'd.b'},
                 'dep': [],
                 'foo': 'foob',
                 'name': 'd.b',
                 'shortname': 'd.b'},
            ],
            True)

    def test_negative_condition(self):
        self._compare_string_config("""
            variants tests [meta1]:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
              - test2:
                   run = "test1"

            !test2: bbb = aaaa
               aaa = 1
            """,
            [
                {'_name_map_file': {'<string>': '(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'wait.long'},
                 'aaa': '1',
                 'bbb': 'aaaa',
                 'dep': [],
                 'name': '(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'wait.long',
                 'tests': 'wait',
                 'time': 'short_time'},
                {'_name_map_file': {'<string>': '(tests=wait).short'},
                 '_short_name_map_file': {'<string>': 'wait.short'},
                 'aaa': '1',
                 'bbb': 'aaaa',
                 'dep': ['(tests=wait).long'],
                 'name': '(tests=wait).short',
                 'run': 'wait',
                 'shortname': 'wait.short',
                 'tests': 'wait',
                 'time': 'long_time'},
                {'_name_map_file': {'<string>': '(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'test2'},
                 'dep': [],
                 'name': '(tests=test2)',
                 'run': 'test1',
                 'shortname': 'test2',
                 'tests': 'test2'},
            ],
            True)

    def test_special_chars(self):
        self._compare_string_config("""
            FILE_2018年度公开课计划表.xlsx = type no_txt, desc (check that unicode filename is handled)
            append_é=start
            append_é+=end
            regexp_é=start
            regexp_é?=end
            append_漢=start
            append_漢+=end
            regexp_漢=start
            regexp_漢?=end
            """,
            [
                {'dep': [],
                 'name': '',
                 'shortname': '',
                 'FILE_2018年度公开课计划表.xlsx': 'type no_txt, desc (check that unicode filename is handled)',
                 'append_é': 'startend',
                 'regexp_é': 'end',
                 'append_漢': 'startend',
                 'regexp_漢': 'end',
                 },
            ],
            True)

    def test_syntax_errors(self):
        self.assertRaises(parser.LexerError,
                          self._compare_string_config, """
                variants tests$:
                  - system1:
                        var = 1
                        var = 2
                        var += a
                        var <= b
                        system = 2
                        s.* ?= ${tests}4
                        s.* ?+= c
                        s.* ?<= d
                        system += 4
                """,
                          [],
                          True)

        self.assertRaises(parser.LexerError,
                          self._compare_string_config, """
                variants tests [defaul$$$$t=system1]:
                  - system1:
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                variants tests [default=system1] wrong:
                  - system1:
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                only xxx...yyy
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                only xxx..,yyy
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                aaabbbb.ddd
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                aaa.bbb:
                  variants test:
                     -sss:
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                variants test [sss = bbb:
                     -sss:
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                variants test [default]:
                     -sss:
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                variants test [default] ddd:
                     -sss:
                """,
                          [],
                          True)

        self.assertRaises(parser.ParserError,
                          self._compare_string_config, """
                variants test [default] ddd
                """,
                          [],
                          True)

        self.assertRaises(parser.LexerError,
                          self._compare_string_config, """
                variants tests:
                  wait:
                       run = "wait"
                       variants:
                         - long:
                            time = short_time
                         - short: long
                            time = long_time
                  - test2:
                       run = "test1"
                """,
                          [],
                          True)

    def test_complicated_filter(self):
        self._compare_string_config("""
            variants tests:
              - wait:
                   run = "wait"
                   variants:
                     - long:
                        time = short_time
                     - short: long
                        time = long_time
                        only (host_os=linux), ( guest_os =    linux  )
              - test2:
                   run = "test1"

            variants guest_os:
              - linux:
                    install = linux
                    no (tests=wait)..short
              - windows:
                    install = windows
                    only test2

            variants host_os:
              - linux:
                    start = linux
              - windows:
                    start = windows
                    only test2
            """,
            [
                {'_name_map_file': {'<string>': '(host_os=linux).(guest_os=linux).(tests=wait).long'},
                 '_short_name_map_file': {'<string>': 'linux.linux.wait.long'},
                 'dep': [],
                 'guest_os': 'linux',
                 'host_os': 'linux',
                 'install': 'linux',
                 'name': '(host_os=linux).(guest_os=linux).(tests=wait).long',
                 'run': 'wait',
                 'shortname': 'linux.linux.wait.long',
                 'start': 'linux',
                 'tests': 'wait',
                 'time': 'short_time'},
                {'_name_map_file': {'<string>': '(host_os=linux).(guest_os=linux).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'linux.linux.test2'},
                 'dep': [],
                 'guest_os': 'linux',
                 'host_os': 'linux',
                 'install': 'linux',
                 'name': '(host_os=linux).(guest_os=linux).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'linux.linux.test2',
                 'start': 'linux',
                 'tests': 'test2'},
                {'_name_map_file': {'<string>': '(host_os=linux).(guest_os=windows).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'linux.windows.test2'},
                 'dep': [],
                 'guest_os': 'windows',
                 'host_os': 'linux',
                 'install': 'windows',
                 'name': '(host_os=linux).(guest_os=windows).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'linux.windows.test2',
                 'start': 'linux',
                 'tests': 'test2'},
                {'_name_map_file': {'<string>': '(host_os=windows).(guest_os=linux).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'windows.linux.test2'},
                 'dep': [],
                 'guest_os': 'linux',
                 'host_os': 'windows',
                 'install': 'linux',
                 'name': '(host_os=windows).(guest_os=linux).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'windows.linux.test2',
                 'start': 'windows',
                 'tests': 'test2'},
                {'_name_map_file': {'<string>': '(host_os=windows).(guest_os=windows).(tests=test2)'},
                 '_short_name_map_file': {'<string>': 'windows.windows.test2'},
                 'dep': [],
                 'guest_os': 'windows',
                 'host_os': 'windows',
                 'install': 'windows',
                 'name': '(host_os=windows).(guest_os=windows).(tests=test2)',
                 'run': 'test1',
                 'shortname': 'windows.windows.test2',
                 'start': 'windows',
                 'tests': 'test2'},
            ],
            True)

    def test_join_substitution(self):
        self._compare_string_config("""
            key0 = "Baz"
            variants:
                - one:
                    key1 = "Hello"
                    key2 = "Foo"

                    test01 = "${key1}"
                    # the following substitutions are still not supported
                    #test02 = "${key1_v1}"
                    #test03 = "${key1_v2}"

                    suffix _v1
                - two:
                    key1 = "Bye"
                    key3 = "Bar"

                    test04 = "${key1}"
                    # the following substitutions are still not supported
                    #test05 = "${key1_v1}"
                    #test06 = "${key1_v2}"

                    suffix _v2
            variants:
                - alpha:
                    # the following substitutions are still not supported
                    #test07 = "${key1}"
                    #test08 = "${key1_v1}"
                    #test09 = "${key1_v2}"
                    #test10 = "${key2}"
                    #test11 = "${key3}"

                    key1 = "Alpha"
                    test12 = "${key1}"

                    join one two
                - beta:
                    # the following substitutions are still not supported
                    #test13 = "${key1}"
                    #test14 = "${key1_v1}"
                    #test15 = "${key1_v2}"
                    #test16 = "${key2}"
                    #test17 = "${key3}"

                    join one two

            test100 = "${key0}"
            # the following substitutions are still not supported
            #test18 = "${key1}"
            #test19 = "${key1_v1}"
            #test20 = "${key1_v2}"
            #test21 = "${key2}"
            #test22 = "${key3}"
            """,
            [
                {'_name_map_file': {'<string>': 'alpha.two'},
                 '_short_name_map_file': {'<string>': 'alpha.two'},
                 'dep': [],
                 'key0': 'Baz',
                 'key1': 'Alpha',
                 'key1_v1': 'Hello',
                 'key1_v2': 'Bye',
                 'key2': 'Foo',
                 'key3': 'Bar',
                 'name': 'alpha.one.two',
                 'shortname': 'alpha.one.two',
                 'test01': 'Hello',
                 #'test02': '${key1_v1}',
                 #'test03': '${key1_v2}',
                 'test04': 'Bye',
                 #'test05': '${key1_v1}',
                 #'test06': '${key1_v2}',
                 #'test07': 'Bye',
                 #'test08': '${key1_v1}',
                 #'test09': '${key1_v2}',
                 #'test10': '${key2}',
                 #'test11': 'Bar',
                 'test12': 'Alpha',
                 #'test18': 'Alpha',
                 #'test19': '${key1_v1}',
                 #'test20': 'Bye',
                 #'test21': '${key2}',
                 #'test22': 'Bar',
                 'test100': 'Baz'},
                {'_name_map_file': {'<string>': 'beta.two'},
                 '_short_name_map_file': {'<string>': 'beta.two'},
                 'dep': [],
                 'key0': 'Baz',
                 'key1_v1': 'Hello',
                 'key1_v2': 'Bye',
                 'key2': 'Foo',
                 'key3': 'Bar',
                 'name': 'beta.one.two',
                 'shortname': 'beta.one.two',
                 'test01': 'Hello',
                 #'test02': '${key1_v1}',
                 #'test03': '${key1_v2}',
                 'test04': 'Bye',
                 #'test05': '${key1_v1}',
                 #'test06': '${key1_v2}',
                 #'test13': 'Bye',
                 #'test14': '${key1_v1}',
                 #'test15': '${key1_v2}',
                 #'test16': '${key2}',
                 #'test17': 'Bar',
                 #'test18': 'Bye',
                 #'test19': '${key1_v1}',
                 #'test20': '${key1_v2}',
                 #'test21': '${key2}',
                 #'test22': 'Bar',
                 'test100': 'Baz'},
            ],
            True)

    def test_double_join(self):
        self._compare_string_config("""
            k1 = v0
            k2 = v0
            ka = v0
            kb = v0
            variants:
                - test1:
                    k1 = v1
                - test2:
                    k2 = v2
            variants:
                - a:
                    ka = va
                    suffix _s1
                - b:
                    kb = vb
                    suffix _s2
            join a b
        """, [
            {
                '_name_map_file': {'<string>': 'b.test1'},
                '_short_name_map_file': {'<string>': 'b.test1'},
                'dep': [],
                'name': 'a.test1.b.test1',
                'shortname': 'a.test1.b.test1',
                'ka_s1': 'va',
                'ka_s2': 'v0',
                'kb_s1': 'v0',
                'kb_s2': 'vb',
                'k1': 'v1',
                'k2': 'v0',
            },
            {
                '_name_map_file': {'<string>': 'b.test2'},
                '_short_name_map_file': {'<string>': 'b.test2'},
                'dep': [],
                'name': 'a.test1.b.test2',
                'shortname': 'a.test1.b.test2',
                'ka_s1': 'va',
                'ka_s2': 'v0',
                'kb_s1': 'v0',
                'kb_s2': 'vb',
                'k1_s1': 'v1',
                'k1_s2': 'v0',
                'k2_s1': 'v0',
                'k2_s2': 'v2',
            },
            {
                '_name_map_file': {'<string>': 'b.test1'},
                '_short_name_map_file': {'<string>': 'b.test1'},
                'dep': [],
                'name': 'a.test2.b.test1',
                'shortname': 'a.test2.b.test1',
                'ka_s1': 'va',
                'ka_s2': 'v0',
                'kb_s1': 'v0',
                'kb_s2': 'vb',
                'k1_s1': 'v0',
                'k1_s2': 'v1',
                'k2_s1': 'v2',
                'k2_s2': 'v0',
            },
            {
                '_name_map_file': {'<string>': 'b.test2'},
                '_short_name_map_file': {'<string>': 'b.test2'},
                'dep': [],
                'name': 'a.test2.b.test2',
                'shortname': 'a.test2.b.test2',
                'ka_s1': 'va',
                'ka_s2': 'v0',
                'kb_s1': 'v0',
                'kb_s2': 'vb',
                'k1': 'v0',
                'k2': 'v2',
            },
        ])


class CommandLineTest(unittest.TestCase):

    def test_dictionary_overrides_follow_file_and_string_inputs(self):
        """CLI dictionaries apply last and retain their order and value syntax."""
        with tempfile.NamedTemporaryFile(mode="w") as config:
            config.write("value = 0\nkept = yes\n")
            config.flush()
            result = subprocess.run(
                [sys.executable, os.path.join(basedir, "parse.py"), "--repr",
                 "--dict", "value=${value}2",
                 "--dict", "reference=${value}",
                 "--dict", "value=${value}3",
                 "--dict", "equals=a=b",
                 "--dict", "empty=",
                 "--dict", "quoted='hello world'",
                 config.name, "--", "value += 1"],
                capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        parameters, = ast.literal_eval(result.stdout)
        for key, value in {
            "value": "0123", "reference": "012", "kept": "yes",
            "equals": "a=b", "empty": "", "quoted": "hello world",
        }.items():
            self.assertEqual(parameters[key], value)

    def test_malformed_dictionary_assignments_are_rejected(self):
        """Malformed assignments fail before attempting to open the file."""
        for assignment in ("missing_equals", "=missing_key", " =blank_key"):
            with self.subTest(assignment=assignment):
                result = subprocess.run(
                    [sys.executable, os.path.join(basedir, "parse.py"),
                     "--dict", assignment, "unused.cfg"],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("expected KEY=VALUE", result.stderr)


class ParserCacheTest(unittest.TestCase):
    def setUp(self):
        parser.Parser.clear_cache()
        self.addCleanup(parser.Parser.clear_cache)

    def test_cached_prefixes_and_branches(self):
        """Reuse files, strings and dictionaries while keeping siblings separate."""
        with tempfile.TemporaryDirectory() as directory:
            filename = os.path.join(directory, "base.cfg")
            Path(directory, "included.cfg").write_text(
                "variants:\n    - a:\n    - b:\n"
            )
            Path(filename).write_text("include included.cfg\n")
            left = parser.Parser(filename)
        file_ast = left.ast
        left.parse_str("only a\n")
        string_ast = left.ast
        left.parse_dict({"left": "1"})
        expected = list(left.get_dicts_gen())

        # Both files are gone: success requires reuse of the cached file prefix.
        repeated = parser.Parser(filename, debug=True)
        self.assertIs(repeated.ast, file_ast)
        self.assertEqual(repeated.filename, filename)
        repeated.parse_str("only a\n")
        self.assertIs(repeated.ast, string_ast)
        right = copy.copy(repeated)
        repeated.parse_dict({"left": "1"})
        self.assertIs(repeated.ast, left.ast)
        self.assertEqual(repeated.steps, left.steps)
        self.assertEqual(list(repeated.get_dicts_gen()), expected)
        self.assertTrue(repeated.debug)
        self.assertFalse(left.debug)

        right.parse_dict({"right": "2"})
        self.assertNotIn("left", next(right.get_dicts_gen()))
        self.assertNotIn("right", next(left.get_dicts_gen()))
        cached_right = parser.Parser(filename)
        cached_right.parse_str("only a\n")
        cached_right.parse_dict({"right": "2"})
        self.assertIs(cached_right.ast, right.ast)

        left.parse_dict({"later": "3"})
        self.assertEqual(list(repeated.get_dicts_gen()), expected)

    def test_cached_traversals_are_independent(self):
        """Cached syntax shares neither iterator progress nor failed filters."""
        config = "variants:\n    - a:\n    - b:\n"
        first, second = parser.Parser(), parser.Parser()
        first.parse_str(config)
        second.parse_str(config)
        self.assertIs(first.ast, second.ast)
        expected = list(first.get_dicts_gen())
        active = first.get_dicts_gen()
        self.assertEqual(next(active), expected[0])
        second.parse_str("only missing\n")
        self.assertEqual(list(second.get_dicts_gen()), [])
        self.assertEqual(list(active), expected[1:])
        self.assertEqual(list(first.get_dicts_gen()), expected)
        restored = parser.Parser()
        restored.parse_str(config)
        self.assertIs(restored.ast, first.ast)
        self.assertEqual(list(restored.get_dicts_gen()), expected)

    def test_cache_options(self):
        """Defaults and expanded groups select distinct, reusable ASTs."""
        config = (
            "variants guest_os [default=linux]:\n"
            "    - linux:\n    - windows:\n"
            "variants host_os:\n    - linux:\n    - @windows:\n"
        )
        systems = ["linux", "windows"]
        cases = (
            (False, [], systems, systems),
            (True, [], ["windows"], ["linux"]),
            (True, ["guest_os"], ["windows"], systems),
            (True, ["host_os"], systems, ["linux"]),
            (True, ["host_os", "guest_os"], systems, systems),
        )
        with tempfile.NamedTemporaryFile(mode="w") as config_file:
            config_file.write(config)
            config_file.flush()
            for from_file in (False, True):
                for defaults, expanded, hosts, guests in cases:
                    with self.subTest(
                        from_file=from_file, defaults=defaults, expanded=expanded
                    ):
                        snapshots = []
                        for _ in range(2):
                            parsed = parser.Parser(defaults=defaults, expand_defaults=expanded)
                            if from_file:
                                parsed.parse_file(config_file.name)
                            else:
                                parsed.parse_str(config)
                            self.assertEqual(
                                [
                                    (d["host_os"], d["guest_os"])
                                    for d in parsed.get_dicts_gen()
                                ],
                                [(host, guest) for host in hosts for guest in guests],
                            )
                            snapshots.append(parsed.ast)
                        self.assertIs(snapshots[0], snapshots[1])

    def test_options_are_recorded_for_each_step(self):
        """Equal final options must not erase differences in prefix options."""
        config = "variants guest_os [default=linux]:\n    - linux:\n    - windows:\n"
        snapshots = []
        cases = ((False, [], 1), (True, ["guest_os"], 2), (True, [], 1))
        for defaults, expanded, count in cases:
            with self.subTest(defaults=defaults, expanded=expanded):
                for repeat in range(2):
                    parsed = parser.Parser(defaults=defaults, expand_defaults=expanded)
                    parsed.parse_str(config)
                    parsed.defaults = True
                    parsed.expand_defaults.clear()
                    parsed.parse_dict({"value": "final"})
                    self.assertEqual(len(list(parsed.get_dicts_gen())), count)
                    if repeat:
                        self.assertIs(parsed.ast, snapshots[-1])
                    else:
                        for previous in snapshots:
                            self.assertIsNot(parsed.ast, previous)
                        snapshots.append(parsed.ast)

    def test_input_order(self):
        """Identical suffixes following different prefixes use distinct ASTs."""
        for values in (("one", "two"), ("two", "one")):
            with self.subTest(values=values):
                snapshots = []
                for _ in range(2):
                    parsed = parser.Parser()
                    for value in values:
                        parsed.parse_dict({"value": value})
                    parsed.parse_str("reference = ${value}\n")
                    self.assertEqual(
                        next(parsed.get_dicts_gen())["reference"], values[-1]
                    )
                    snapshots.append(parsed.ast)
                self.assertIs(snapshots[0], snapshots[1])

    def test_dictionary_entry_order(self):
        """Dictionary entry order affects substitution and the cached prefix."""
        for entries, expected in (
            ((("value", "final"), ("reference", "${value}")), "final"),
            ((("reference", "${value}"), ("value", "final")), "initial"),
        ):
            with self.subTest(entries=entries):
                snapshots = []
                for _ in range(2):
                    parsed = parser.Parser()
                    parsed.parse_dict({"value": "initial"})
                    parsed.parse_dict(dict(entries))
                    self.assertEqual(next(parsed.get_dicts_gen())["reference"], expected)
                    snapshots.append(parsed.ast)
                self.assertIs(snapshots[0], snapshots[1])

    def test_input_kinds(self):
        """Dictionary, string and file calls keep their own source history."""
        with tempfile.NamedTemporaryFile(mode="w") as config:
            config.write("value = original\n")
            config.flush()
            calls = (
                ("dict", {"value": "original"}),
                ("str", "include %s\n" % config.name),
                ("str", "value = original\n"),
                ("file", config.name),
            )
            for kind, content in calls:
                with self.subTest(kind=kind, content=content):
                    first, second = parser.Parser(), parser.Parser()
                    for parsed in (first, second):
                        getattr(parsed, "parse_" + kind)(content)
                        self.assertEqual(parsed.steps[0][0], kind)
                        self.assertEqual(
                            next(parsed.get_dicts_gen())["value"], "original"
                        )
                        self.assertEqual(
                            parsed.filename, config.name if kind == "file" else None
                        )
                    self.assertIs(first.ast, second.ast)

    def test_failed_parse_does_not_poison_cache(self):
        """Failed extensions preserve the prefix and allow a corrected retry."""
        parsed = parser.Parser()
        parsed.parse_dict({"value": "original"})
        snapshot, steps = parsed.ast, parsed.steps
        with tempfile.NamedTemporaryFile(mode="w") as config:
            config.write("value = changed\nbroken ?! value\n")
            config.flush()
            for kind, content in (
                ("dict", {"value": "changed\nbroken ?! value"}),
                ("str", "value = changed\nbroken ?! value\n"),
                ("file", config.name),
            ):
                with self.subTest(kind=kind):
                    with self.assertRaises(parser.ParserError):
                        getattr(parsed, "parse_" + kind)(content)
                    self.assertIs(parsed.ast, snapshot)
                    self.assertIs(parsed.steps, steps)
                    self.assertIsNone(parsed.filename)
            config.seek(0)
            config.truncate()
            config.write("value = corrected\n")
            config.flush()
            parsed.parse_file(config.name)
        repeated = parser.Parser()
        repeated.parse_dict({"value": "original"})
        repeated.parse_file(config.name)
        self.assertIs(repeated.ast, parsed.ast)
        self.assertEqual(next(repeated.get_dicts_gen())["value"], "corrected")

    def test_bypass_and_clear_cache(self):
        """Explicit bypass and clearing refresh files and their includes."""
        with tempfile.TemporaryDirectory() as directory:
            filename = os.path.join(directory, "base.cfg")
            included = Path(directory, "included.cfg")
            Path(filename).write_text("include included.cfg\n")
            included.write_text("value = original\n")
            cached = parser.Parser(filename)
            included.write_text("value = updated\n")
            fresh = parser.Parser(filename, cache=False)
            self.assertEqual(next(fresh.get_dicts_gen())["value"], "updated")
            self.assertIsNot(fresh.ast, cached.ast)
            self.assertIs(parser.Parser(filename).ast, cached.ast)
            parser.Parser.clear_cache()
            refreshed = parser.Parser(filename)
            self.assertEqual(next(refreshed.get_dicts_gen())["value"], "updated")
            self.assertIsNot(refreshed.ast, cached.ast)
            self.assertEqual(next(cached.get_dicts_gen())["value"], "original")

            # The old parser's prefix no longer matches the rebuilt cache.
            refreshed.parse_dict({"extra": "1"})
            cached.parse_dict({"extra": "1"})
            self.assertEqual(next(cached.get_dicts_gen())["value"], "original")
            self.assertEqual(next(refreshed.get_dicts_gen())["value"], "updated")

    def test_direct_ast_assignment(self):
        """Manually replaced snapshots neither read nor pollute prefix entries."""
        source = parser.Parser(cache=False)
        source.parse_dict({"external": "retained"})
        for has_prefix in (False, True):
            with self.subTest(has_prefix=has_prefix):
                normal = parser.Parser()
                if has_prefix:
                    normal.parse_str("value = prefix\n")
                replaced = copy.copy(normal)
                normal.parse_dict({"value": "child"})
                replaced.ast = source.ast
                replaced.parse_dict({"value": "child"})
                replaced.parse_dict({"later": "1"})
                self.assertEqual(next(replaced.get_dicts_gen())["external"], "retained")
                self.assertNotIn("external", next(normal.get_dicts_gen()))
                repeated = parser.Parser()
                if has_prefix:
                    repeated.parse_str("value = prefix\n")
                repeated.parse_dict({"value": "child"})
                self.assertIs(repeated.ast, normal.ast)
                self.assertNotIn("external", next(repeated.get_dicts_gen()))

    def test_relative_paths(self):
        """Relative files and includes resolve separately in each working directory."""
        original_directory = os.getcwd()
        try:
            with tempfile.TemporaryDirectory() as directory:
                for value in ("left", "right"):
                    location = Path(directory, value)
                    location.mkdir()
                    (location / "base.cfg").write_text("include included.cfg\n")
                    (location / "included.cfg").write_text("value = %s\n" % value)
                    os.chdir(location)
                    for kind, content in (
                        ("str", "include included.cfg\n"),
                        ("file", "base.cfg"),
                    ):
                        with self.subTest(value=value, kind=kind):
                            snapshots = []
                            for _ in range(2):
                                parsed = parser.Parser()
                                getattr(parsed, "parse_" + kind)(content)
                                self.assertEqual(
                                    next(parsed.get_dicts_gen())["value"], value
                                )
                                snapshots.append(parsed.ast)
                            self.assertIs(snapshots[0], snapshots[1])
                    os.chdir(original_directory)
        finally:
            os.chdir(original_directory)

    def test_thread_isolation(self):
        """Independent threads cache locally because Rust ASTs are not sendable."""
        main = parser.Parser()
        main.parse_dict({"value": "shared input"})

        def parse_in_worker():
            first, second = parser.Parser(), parser.Parser()
            first.parse_dict({"value": "shared input"})
            second.parse_dict({"value": "shared input"})
            return next(second.get_dicts_gen())["value"], first.ast is second.ast

        with ThreadPoolExecutor(max_workers=1) as executor:
            self.assertEqual(
                executor.submit(parse_in_worker).result(), ("shared input", True)
            )
        repeated = parser.Parser()
        repeated.parse_dict({"value": "shared input"})
        self.assertIs(repeated.ast, main.ast)


if __name__ == '__main__':
    unittest.main()
