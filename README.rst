Cartesian product and coproduct variantization of test parameters
=================================================================

Installation
------------

Currently we recommend simple local installation via pip

::

    cd cartconf
    pip install -e .

Direct python parser use
------------------------

Given the Cartesian configuration file `example1.cfg`

::

    variants:
        - qemu_kvm_fedora:

        - qemu_kvm_centos:

        - qemu_kvm_ubuntu:

        - qemu_kvm_kali:

        - qemu_kvm_windows_7:

        - qemu_kvm_windows_10:

    variants:
        - vm1:
            main_vm = vm1
            only qemu_kvm_centos, qemu_kvm_fedora
            suffix _vm1
        - vm2:
            main_vm = vm2
            only qemu_kvm_windows_10, qemu_kvm_windows_7
            suffix _vm2
        - vm3:
            main_vm = vm3
            only qemu_kvm_ubuntu, qemu_kvm_kali
            suffix _vm3

    join vm1 vm2 vm3

This can be parsed using `cartconf` as

::

    ./parse.py tests/example1.cfg "no qemu_kvm_centos"

which will result in the following parameter dictionaries

::

    dict    1:  vm1.qemu_kvm_fedora.vm2.qemu_kvm_windows_7.vm3.qemu_kvm_ubuntu
    dict    2:  vm1.qemu_kvm_fedora.vm2.qemu_kvm_windows_7.vm3.qemu_kvm_kali
    dict    3:  vm1.qemu_kvm_fedora.vm2.qemu_kvm_windows_10.vm3.qemu_kvm_ubuntu
    dict    4:  vm1.qemu_kvm_fedora.vm2.qemu_kvm_windows_10.vm3.qemu_kvm_kali

Avocado varianter plugin use
----------------------------

Given the Cartesian configuration file `example2.cfg`

::

    word = abc
    variants:
        - a:
            x = va
            word = ${x}
        - b:
            x = vb
    variants:
        - 1:
            y = w1
        - 2:
            y = w2
            word = ${y}

This can be parsed using the `cartconf` avocado varianter plugin as

::

    avocado variants -C tests/example2.cfg -o aaa=bbb c=d --only a 1

which will result in a job with the following test parameters

::

    dict    1:  1.a
        _name_map_file = {'example.cfg': '1.a'}
        _short_name_map_file = {'example.cfg': '1.a'}
        aaa = bbb
        c = d
        dep = []
        name = 1.a
        shortname = 1.a
        word = va
        x = va
        y = w1

Rust library and command-line parser use
----------------------------------------

The Rust library and its ``cartconf`` binary use the same parser implementation::

    cargo build
    cargo run -- tests/example1.cfg -- "no qemu_kvm_centos"

Both command-line parsers accept repeatable ``-D/--dict KEY=VALUE`` options.
They parse the file first, then extra configuration strings, then dictionary
assignments in option order. For example::

    cargo run -- --dict word=overwritten --dict 'reference=${word}' tests/example2.cfg -- "only a"
    ./parse.py --dict word=overwritten --dict 'reference=${word}' tests/example2.cfg -- "only a"

Each option supplies a one-entry dictionary to ``parse_dict()``. Values follow
the usual configuration quoting and substitution rules; an empty value is valid.

Rust consumers can use the public API directly::

    use cartconf::{parse_dicts, ParamKeyHashMapExt};

    fn main() -> Result<(), Box<dyn std::error::Error>> {
        pyo3::Python::initialize();
        let dicts = parse_dicts(
            String::new(), "param = val\n".to_string(), None, false, None,
        )?;
        for dict in dicts {
            println!("{:?}", dict.get_str("param"));
        }
        Ok(())
    }

For incremental parsing and streaming dictionary generation, use ``Tree`` and
``PreDict`` as described below.

PyO3 remains a required dependency. Standalone callers initialize Python to
support the ``PyErr`` values returned by the Rust API. Of course, if there is
ever higher interest for the rust crate equivalent we may make PyO3 optional
and de-prioritize the python exports and python errors.

Main Rust structures for parsing
--------------------------------

Parsed syntax and dictionary generation are represented by separate structures,
the former represented by an immutable AST while the latter by traversal state
machine:

* ``Node`` describes a variant or conditional block: names and labels,
  dependencies, content steps and links to further nodes. Child and conditional
  nodes use shared ``Rc<Node>`` handles; content processing reads their syntax
  without mutating it. Detached nodes remain editable for construction and
  inspection. Nodes carry no traversal state or failure history.

* ``Tree`` holds the root of an immutable abstract syntax tree (AST). Its
  ``parse_dict()``, ``parse_str()`` and ``parse_file()`` methods return a new
  snapshot, copying the root and sharing existing descendants. Retaining a tree
  therefore preserves a configuration independently of later parsing.
  Dictionary parsing accepts a Python dictionary in insertion order, using the
  same Python-facing entry point as string and file parsing.
  Dictionary entries feed the reader one assignment at a time, without building
  one combined configuration string. They reuse the same lexer and parser as
  strings and files, preserving quoting, substitution and multiline syntax.

* ``PreDict`` is a stateful dictionary evaluator. Its branch holds shared nodes;
  traversal frames accumulate context, content, names and dependencies.
  ``update_from_tree(snapshot)`` supplies a shared root for evaluation. Failure
  records belong to the evaluator and are indexed by node ID: they survive
  frame resets but are checked against the current filters and context before
  pruning another visit.

  Each join selection uses a separate evaluator seeded from processed parent
  frames, including caller-supplied initial state, with fresh traversal and
  failure history. Join expansion stores join-free instructions and the
  selection's ``only`` filter in ``processed_content``, preserving the shared
  nodes. Evaluation borrows content and label strings, copying retained
  instructions and output values as needed.

* ``Parser`` is the Python interface holding the current snapshot in ``ast``.
  Parsing replaces that snapshot. Each active ``get_dicts_gen()`` iterator owns
  a fresh ``PreDict`` and can interleave with others; further parsing leaves its
  snapshot unchanged.

  ``iter_params()`` yields the same dictionaries, raising
  ``cartconf.parser.EmptyCartesianProduct`` when no variant exists.
  ``get_params(dict_index=0, verbose=False)`` selects one dictionary by its
  zero-based index and raises ``ValueError`` if that index is unavailable.
  With ``verbose=True`` it prints every variant's short name in a single
  traversal while retaining the requested selection. Both methods return
  ordinary Python dictionaries. ``str(parser)`` describes its parsing inputs.

  ``parse_dict(parameters)``, ``parse_str(text)`` and ``parse_file(path)``
  parse immediately, in the order called. The Python wrapper snapshots dictionary
  entries for caching and forwards them to Rust, where they become
  ``key = value`` assignments in insertion order, using the same quoting and
  substitution rules as configuration strings. For example, parsing a base file,
  then a restriction string, then an overwrite dictionary applies all three
  inputs in that order::

      from cartconf.parser import Parser

      parser = Parser("tests/example2.cfg")
      parser.parse_str("only a\n")
      parser.parse_dict({"word": "overwritten", "reference": "${word}"})

  Its read-only ``steps`` tuple records successful top-level parsing calls as
  ``("dict", assignments)``, ``("str", text)`` or ``("file", path)`` entries
  in order. Dictionary steps retain assignment text, so later changes to the
  input dictionary do not alter the history. Includes are
  represented by their enclosing call; file entries retain the supplied path,
  not a copy of the file contents. Failed calls leave the AST and history intact.

  ``copy.copy(parser)`` shares the immutable AST and history while copying the
  mutable ``expand_defaults`` option. Each copy can then parse further inputs
  independently, without replaying earlier steps. Parsing remains immediate;
  history is a record of calls through ``Parser``, not a deferred recipe or a
  reconstruction of an AST assigned directly by a caller.

  Parsers reuse AST snapshots for matching prefixes of parsing calls. The cache
  is a nested tree with an AST and child entries at each step, shared between
  parser instances in the same thread. Each step's key includes its input kind,
  content, ``defaults``, a snapshot of ``expand_defaults`` and the working
  directory used to resolve relative paths. Parser copies share immutable ASTs;
  each dictionary iterator still owns its own evaluation state. Directly
  assigning ``ast`` bypasses caching when it no longer matches the recorded
  prefix.

  Files and their includes are assumed unchanged while cached.
  Call ``Parser.clear_cache()`` after editing configuration files,
  then start a new parser, or use ``Parser(cache=False)`` to always parse fresh
  inputs. Clearing the current thread's cache leaves existing parser snapshots
  intact. A cleared prefix must be parsed by a new parser before it can be
  reused again.

There are additional structures for ``ContentStep``, ``Label`` and even ``Lexer``
and ``Reader`` as well as low level enums for ``Tokens`` and ``Filters`` but the
above focuses on the highest level interface.

Backus-Naur form style grammar
------------------------------

Filter syntax:

* ``,`` means ``OR``
* ``..`` means ``AND``
* ``.`` means ``IMMEDIATELY-FOLLOWED-BY``
* ``(xx=yy)`` where ``xx=VARIANT_NAME`` and ``yy=VARIANT_VALUE``

Example:

::

     qcow2..(guest_os=Fedora).14, RHEL.6..raw..boot, smp2..qcow2..migrate..ide

means match all dicts whose names have:

::

    (qcow2 AND ((guest_os=Fedora) IMMEDIATELY-FOLLOWED-BY 14)) OR
    ((RHEL IMMEDIATELY-FOLLOWED-BY 6) AND raw AND boot) OR
    (smp2 AND qcow2 AND migrate AND ide)

Note:

* ``qcow2..Fedora.14`` is equivalent to ``Fedora.14..qcow2``.
* ``qcow2..Fedora.14`` is not equivalent to ``qcow2..14.Fedora``.
* ``ide, scsi`` is equivalent to ``scsi, ide``.

Filters can be used in 3 ways:

::

    only <filter>
    no <filter>
    <filter>:

The last one starts a conditional block.

Formal definition: Regexp come from `python <http://docs.python.org/2/library/re.html>`__.
They're not deterministic, but more readable for people. Spaces between
terminals and nonterminals are only for better reading of definitions.

The base of the definitions come verbatim as follows:


::

    E = {\\n, #, :, "-", =, +=, <=, ~=, ?=, ?+=, ?<=, !, < , del, @, variants, include, only, no, name, value}

    N = {S, DEL, FILTER, FILTER_NAME, FILTER_GROUP, PN_FILTER_GROUP, STAT, VARIANT, VAR-TYPE, VAR-NAME, VAR-NAME-F, VAR, COMMENT, TEXT, DEPS, DEPS-NAME-F, META-DATA, IDENTIFIER}``


    I = I^n | n in N              // indentation from start of line
                                  // where n is indentation length.
    I = I^n+x | n,x in N          // indentation with shift

    start symbol = S
    end symbol = eps

    S -> I^0+x STATV | eps

    I^n    STATV
    I^n    STATV

    I^n STATV -> I^n STATV \\n I^n STATV | I^n STAT | I^n variants VARIANT
    I^n STAT -> I^n STAT \\n I^n STAT | I^n COMMENT | I^n include INC
    I^n STAT -> I^n del DEL | I^n FILTER

    DEL -> name \\n

    I^n STAT -> I^n name = VALUE | I^n name += VALUE | I^n name <= VALUE | I^n name ~= VALUE
    I^n STAT -> I^n name ?= VALUE | I^n name ?+= VALUE | I^n name ?<= VALUE

    VALUE -> TEXT \\n | 'TEXT' \\n | "TEXT" \\n

    COMMENT_BLOCK -> #TEXT | //TEXT
    COMMENT ->  COMMENT_BLOCK\\n
    COMMENT ->  COMMENT_BLOCK\\n

    TEXT = [^\\n] TEXT            //python format regexp

    I^n    variants VAR #comments:             add possibility for comment
    I^n+x       VAR-NAME: DEPS
    I^n+x+x2        STATV
    I^n         VAR-NAME:

    IDENTIFIER -> [A-Za-z0-9][A-Za-z0-9_-]*

    VARIANT -> VAR COMMENT_BLOCK\\n I^n+x VAR-NAME
    VAR -> VAR-TYPE: | VAR-TYPE META-DATA: | :         // Named | unnamed variant

    VAR-TYPE -> IDENTIFIER

    variants _name_ [xxx] [zzz=yyy] [uuu]:

    META-DATA -> [IDENTIFIER] | [IDENTIFIER=TEXT] | META-DATA META-DATA

    I^n VAR-NAME -> I^n VAR-NAME \\n I^n VAR-NAME | I^n VAR-NAME-N \\n I^n+x STATV
    VAR-NAME-N -> - @VAR-NAME-F: DEPS | - VAR-NAME-F: DEPS
    VAR-NAME-F -> [a-zA-Z0-9\\._-]+                  // Python regexp

    DEPS -> DEPS-NAME-F | DEPS-NAME-F,DEPS
    DEPS-NAME-F -> [a-zA-Z0-9\\._- ]+                // Python regexp

    INC -> name \\n


    FILTER_GROUP: STAT
        STAT

    I^n STAT -> I^n PN_FILTER_GROUP | I^n ! PN_FILTER_GROUP

    PN_FILTER_GROUP -> FILTER_GROUP: \\n I^n+x STAT
    PN_FILTER_GROUP -> FILTER_GROUP: STAT \\n I^n+x STAT

    only FILTER_GROUP
    no FILTER_GROUP

    FILTER -> only FILTER_GROUP \\n | no FILTER_GROUP \\n

    FILTER_GROUP -> FILTER_NAME
    FILTER_GROUP -> FILTER_GROUP..FILTER_GROUP
    FILTER_GROUP -> FILTER_GROUP,FILTER_GROUP

    FILTER_NAME -> FILTER_NAME.FILTER_NAME
    FILTER_NAME -> VAR-NAME-F | (VAR-NAME-F=VAR-NAME-F)
