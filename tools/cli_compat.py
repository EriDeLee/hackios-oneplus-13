"""Expose one spelling in help while accepting scripts written for older builds."""
import argparse


def renamed_option(parser, name, old_name, *, required=False, **options):
    group = parser.add_mutually_exclusive_group(required=required)
    current = group.add_argument(name, **options)
    group.add_argument(old_name, dest=current.dest, **{**options, "help": argparse.SUPPRESS})
