"""
Django 4.2 predates Python 3.14, where copying a template context fails and every admin page with it.
This is Django's own later fix, applied only where it is needed. Delete it after upgrading Django.
"""

import sys
from copy import copy

import django


def apply():
    if sys.version_info < (3, 14) or django.VERSION >= (5, 2):
        return
    from django.template.context import BaseContext

    def __copy__(self):
        duplicate = BaseContext()
        duplicate.__class__ = self.__class__
        duplicate.__dict__ = copy(self.__dict__)
        duplicate.dicts = self.dicts[:]
        return duplicate

    BaseContext.__copy__ = __copy__
