"""tf CLI 진입점 — python -m taskforce.tf"""
import sys

from .cli import tf_main

sys.exit(tf_main())
