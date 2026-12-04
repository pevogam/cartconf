"""
Module for readers, lexers, and parsers as well as their components.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Generator

from .exceptions import *
from .filters import *
from .tokens import *
from .cartconf import lexer
from .cartconf import parser

LOG = logging.getLogger("avocado." + __name__)

LexerError = lexer.LexerError
Reader = lexer.Reader
Lexer = lexer.Lexer

ParserError = parser.ParserError
Label = parser.Label
Node = parser.Node
Tree = parser.Tree
PreDict = parser.PreDict
Params = parser.Params


class EmptyCartesianProduct(Exception):
    """Empty Cartesian product of variants."""

    def __init__(self, message: str) -> None:
        super().__init__(
            "Check for self-excluding variants in your current configuration:\n"
            "Empty Cartesian product of parameters!\n" + message
        )


class Parser(object):

    # Cache parsing prefixes as {key: {"ast": Tree, "children": {...}}}.
    # Rust Tree objects cannot be shared across threads.
    _parse_cache = threading.local()

    @property
    def node(self):
        """Return a detached root for inspecting the parsed snapshot."""
        return self.ast.node

    @property
    def steps(self) -> tuple[tuple[str, str], ...]:
        """Return successful top-level parse calls as (kind, input) pairs."""
        return self._steps

    def __init__(
        self,
        filename: str = None,
        defaults: bool = False,
        expand_defaults: list[str] = None,
        debug: bool = False,
        cache: bool = True,
    ) -> None:
        """
        Initialize the parser.

        :param filename: file path to parse from
        :param defaults: whether to use default variants
        :param expand_defaults: list of default variants to expand
        :param debug: whether to enable debug logging
        :param cache: whether to reuse and store ASTs for matching parsing prefixes
        """
        self.ast = Tree()
        self._initial_ast = self.ast
        self._cache_keys = ()
        self._steps = ()
        self.debug = debug
        self.defaults = defaults
        self.expand_defaults = list(expand_defaults or [])
        self.cache = cache
        self._selection = None
        self._selection_ast = None
        self._selection_options = None

        self.filename = filename
        if self.filename:
            self.parse_file(self.filename)

    def __copy__(self) -> "Parser":
        """Share immutable syntax and history, with independent parser options."""
        new = object.__new__(type(self))
        new.__dict__ = self.__dict__.copy()
        new.expand_defaults = self.expand_defaults.copy()
        return new

    def __str__(self) -> str:
        """Describe the inputs used to produce this parser's snapshot."""
        report = "Parsing parameters with the following configuration:\n"
        labels = {"dict": "dictionary", "str": "string", "file": "file"}
        for kind, content in self.steps:
            content = content.rstrip("\n").replace("\n", "\n\t\t")
            report += f"\tParsed {labels[kind]}:\n\t\t{content}\n"
        return report

    @classmethod
    def clear_cache(cls) -> None:
        """Discard this thread's cached ASTs, for example after editing configs."""
        cls._parse_cache.entries = {}

    def _get_cache(self) -> dict | None:
        """Find cached children only when the prefix still identifies this AST."""
        if not hasattr(self._parse_cache, "entries"):
            self.clear_cache()
        cache_ref = self._parse_cache.entries
        cached_ast = self._initial_ast
        for key in self._cache_keys:
            entry = cache_ref.get(key)
            if entry is None:
                return None
            cached_ast = entry["ast"]
            cache_ref = entry["children"]
        # Directly assigning ast must not reuse or populate another prefix.
        return cache_ref if cached_ast is self.ast else None

    def _debug(self, s, *args):
        if self.debug:
            LOG.debug(s, *args)

    def _warn(self, s, *args):
        LOG.warn(s, *args)

    def parse_dict(self, cfgdict: dict[str, str]) -> None:
        """
        Parse dictionary entries as ordered configuration assignments.

        :param cfgdict: parameters to add or overwrite

        Values use the same quoting and substitution rules as parse_str().
        The history retains assignment text independently of the input dictionary.
        """
        self._parse("dict", {key: str(value) for key, value in cfgdict.items()})

    def parse_str(self, cfgstr: str) -> None:
        """
        Parse a string.

        :param cfgstr: configuration string to parse
        """
        self._parse("str", cfgstr)

    def parse_file(self, cfgfile: str) -> None:
        """
        Parse a file.

        :param cfgfile: configuration file path to parse
        """
        self._parse("file", cfgfile)

    def _parse(self, kind: str, content: dict[str, str] | str) -> None:
        """Extend the snapshot and record an input only after successful parsing."""
        key = (
            kind,
            (
                tuple((str(key), value) for key, value in content.items())
                if kind == "dict"
                else content
            ),
            self.defaults,
            tuple(self.expand_defaults),
            os.getcwd(),
        )
        cache_ref = self._get_cache() if self.cache else None
        entry = cache_ref.get(key) if cache_ref is not None else None
        if entry is None:
            parse = getattr(self.ast, "parse_" + kind)
            ast = parse(
                content,
                defaults=self.defaults,
                expand_defaults=self.expand_defaults,
            )
            if cache_ref is not None:
                cache_ref[key] = {"ast": ast, "children": {}}
        else:
            ast = entry["ast"]
        self.ast = ast
        if kind == "file":
            self.filename = content
        history = (
            "".join("%s = %s\n" % item for item in content.items())
            if kind == "dict"
            else content
        )
        self._steps += ((kind, history),)
        self._cache_keys += (key,)

    def select(self, params: Params) -> "Parser":
        """Copy this recipe with one exported result selected and cached."""
        if not params.belongs_to(self.ast):
            raise ValueError("Parameters belong to a different parser snapshot")
        selected = self.__copy__()
        selected._selection = params
        selected._selection_ast = self.ast
        selected._selection_options = (params.defaults, tuple(params.expand_defaults))
        return selected

    def _get_pre_dict(self) -> PreDict | None:
        if self.ast.is_empty():
            return None
        pre_dict = PreDict(defaults=self.defaults, expand_defaults=self.expand_defaults)
        if self._selection is not None:
            pre_dict.select(self._selection)
        return pre_dict if pre_dict.update_from_tree(self.ast) else None

    def get_params_gen(self) -> Generator[Params, None, None]:
        """Export cached variants, preserving their filter context and choices."""
        if self._has_cached_selection():
            yield self._selection
            return
        pre_dict = self._get_pre_dict()
        if pre_dict is None:
            raise EmptyCartesianProduct(str(self))
        params = pre_dict.get_params()
        if params is None:
            raise EmptyCartesianProduct(str(self))
        while params is not None:
            yield params
            params = pre_dict.get_params()

    def _has_cached_selection(self) -> bool:
        return (
            self._selection is not None
            and self.ast is self._selection_ast
            and (self.defaults, tuple(self.expand_defaults)) == self._selection_options
        )

    def get_dicts_gen(
        self,
        skipdups: bool = True,
    ) -> Generator[dict[str, str], None, None]:
        """
        Get dictionaries from a parser and given or its current node.

        :returns: dictionary generator
        """
        if self._has_cached_selection() and skipdups:
            yield self._selection.get_dict()
            return
        pre_dict = self._get_pre_dict()
        if pre_dict is None:
            return
        while True:
            d = pre_dict.get_dicts(dropsufs=True, skipdups=skipdups)
            if d is None:
                break
            yield d

    def get_dicts(
        self,
        skipdups: bool = True,
    ) -> Generator[dict[str, str], None, None]:
        """
        Get dictionaries from a parser and given or its current node (legacy).

        :returns: dictionary generator
        """
        LOG.warning(
            "Using get_dicts() is deprecated, use get_dicts_gen() instead",
        )
        for d in self.get_dicts_gen(skipdups=skipdups):
            yield d

    def iter_params(self) -> Generator[dict[str, str], None, None]:
        """Yield dictionaries, rejecting an empty Cartesian product.

        :returns: parameter dictionary generator for the configured variants
        :raises EmptyCartesianProduct: if no variant exists
        """
        dictionaries = self.get_dicts_gen()
        try:
            first = next(dictionaries)
        except StopIteration:
            raise EmptyCartesianProduct(str(self)) from None
        yield first
        yield from dictionaries

    def get_params(self, dict_index: int = 0, verbose: bool = False) -> dict[str, str]:
        """Select a parameter dictionary, optionally printing all variants.

        :param dict_index: index of the dictionary to select
        :param verbose: whether to log inputs and print all variant names
        :returns: selected parameter dictionary
        :raises EmptyCartesianProduct: if no variant exists
        :raises ValueError: if the requested dictionary index does not exist
        """
        dictionaries = self.iter_params()
        if verbose:
            LOG.debug(self)
        selected = None
        for index, parameters in enumerate(dictionaries):
            if verbose:
                print("dict %4d:  %s" % (index + 1, parameters["shortname"]))
            if index == dict_index:
                if not verbose:
                    return parameters
                selected = parameters
        if selected is not None:
            return selected
        raise ValueError(f"There must be a configuration for the restriction:\n{self}")
