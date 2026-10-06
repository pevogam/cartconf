#!/usr/bin/env python

"""
Main runnable module.
"""

import optparse
import logging

from cartconf.parser import Parser


LOG = logging.getLogger("avocado." + __name__)
options = None


def print_dicts_default(options, dicts):
    """Print dictionaries in the default mode"""
    for count, d in enumerate(dicts):
        if options.fullname:
            print("dict %4d:  %s" % (count + 1, d["name"]))
        else:
            print("dict %4d:  %s" % (count + 1, d["shortname"]))
        if options.contents:
            keys = list(d.keys())
            keys.sort()
            for key in keys:
                print("    %s = %s" % (key, d[key]))


# pylint: disable=W0613
def print_dicts_repr(options, dicts):
    import pprint

    print("[")
    for d in dicts:
        print("%s," % (pprint.pformat(d)))
    print("]")


def print_dicts(options, dicts):
    if options.repr_mode:
        print_dicts_repr(options, dicts)
    else:
        print_dicts_default(options, dicts)


if __name__ == "__main__":
    parser = optparse.OptionParser(
        "usage: %prog [options] filename "
        "[extra code] ...\n\nExample:\n\n    "
        '%prog tests.cfg "only my_set" "no qcow2"'
    )
    parser.add_option(
        "-D",
        "--dict",
        dest="extra_dicts",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Dictionary assignment to parse after all extra code (repeatable)",
    )
    parser.add_option(
        "-v",
        "--verbose",
        dest="debug",
        action="store_true",
        default=False,
        help="include debug messages in console output",
    )
    parser.add_option(
        "-f",
        "--fullname",
        dest="fullname",
        action="store_true",
        default=False,
        help="show full dict names instead of short names",
    )
    parser.add_option(
        "-c",
        "--contents",
        dest="contents",
        action="store_true",
        default=False,
        help="show dict contents",
    )
    parser.add_option(
        "-r",
        "--repr",
        dest="repr_mode",
        action="store_true",
        default=False,
        help="output parsing results Python format",
    )
    parser.add_option(
        "-d",
        "--defaults",
        dest="defaults",
        action="store_true",
        default=False,
        help="use only default variant of variants if there" " is some",
    )
    parser.add_option(
        "-e",
        "--expand",
        dest="expand",
        type="string",
        help="list of vartiant which should be expanded when"
        ' defaults is enabled.  "name, name, name"',
    )
    parser.add_option(
        "-s",
        "--skip-dups",
        dest="skipdups",
        action="store_false",
        default=True,
        help="Don't drop variables with different suffixes and same val",
    )

    options, args = parser.parse_args()
    if not args:
        parser.error("filename required")

    extra_dicts = []
    for assignment in options.extra_dicts:
        key, separator, value = assignment.partition("=")
        if not separator or not key.strip():
            parser.error("--dict expected KEY=VALUE with a nonempty key")
        extra_dicts.append({key.strip(): value})

    if options.debug:
        LOG.setLevel(logging.DEBUG)

    expand = []
    if options.expand:
        expand = [x.strip() for x in options.expand.split(",")]
    c = Parser(
        args[0], defaults=options.defaults, expand_defaults=expand, debug=options.debug
    )
    for s in args[1:]:
        c.parse_str(s)
    for cfgdict in extra_dicts:
        c.parse_dict(cfgdict)

    if options.debug:
        print(c.node.dump(0, True))

    dicts = c.get_dicts_gen(skipdups=options.skipdups)
    print_dicts(options, dicts)
