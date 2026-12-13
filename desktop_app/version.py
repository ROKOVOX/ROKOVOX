"""Application version. Change only for an agreed release."""

import re


APP_VERSION = '0.11.2'
VERSION_PATTERN = re.compile(r'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}')
