"""Lightweight selection; importing this module loads no lexical rules."""
from enum import Enum


class LexiconMode(str, Enum):
    HARD = 'hard'
    ORIGINAL = 'original'
    SOFT = 'soft'
