"""Read and preserve a pre-existing R1 journal for offline rollback evidence."""

import os
import re
import shutil
import tempfile
from pathlib import Path

from live_e2e.elevenlabs_account import CreditLimitError
from .credit_attempt import validate_attempt


FILENAME = 'tts-credit-holds.json'
BACKUP_FILENAME = 'tts-credit-holds.r1-backup.json'
MAX_HOLDS = 4096
MAX_ACCOUNTS = 32
MAX_JOURNAL_BYTES = 24 * 1024 * 1024
_HEX = re.compile('[0-9a-f]{64}')


def preserve_legacy_journal(directory):
    """Keep a byte-for-byte R1 backup once, outside the synthesis path."""
    journal = directory / FILENAME
    backup = directory / BACKUP_FILENAME
    if backup.exists() or not journal.exists():
        return
    temporary = None
    try:
        with journal.open('rb') as source, tempfile.NamedTemporaryFile(
                dir=directory, prefix='.tts-credit-backup-', delete=False) as target:
            temporary = Path(target.name)
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        try:
            if os.name == 'nt':
                os.rename(temporary, backup)
            else:
                os.link(temporary, backup)
        except FileExistsError:
            pass
    except OSError:
        raise CreditLimitError('credit_backup_unavailable') from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def validate_credit_state(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'accounts'}
            or type(value['schema_version']) is not int or value['schema_version'] not in (1,2)):
        raise ValueError('invalid_credit_journal')
    accounts = value['accounts']
    if not isinstance(accounts, dict) or len(accounts) > MAX_ACCOUNTS:
        raise ValueError('invalid_credit_journal')
    version=value['schema_version']
    for account, state in accounts.items():
        expected={'completed','holds'} if version==1 else {'completed','holds','attempts','permits'}
        if (not _HEX.fullmatch(account) or not isinstance(state, dict)
                or set(state) != expected or type(state['completed']) is not int
                or state['completed'] < 0 or not isinstance(state['holds'], dict)
                or len(state['holds']) > MAX_HOLDS):
            raise ValueError('invalid_credit_journal')
        for key, units in state['holds'].items():
            if not re.fullmatch('[0-9a-f]{32}|[0-9a-f]{64}',key) or type(units) is not int or units <= 0:
                raise ValueError('invalid_credit_journal')
        if version==1:
            if any(not _HEX.fullmatch(key) for key in state['holds']):
                raise ValueError('invalid_legacy_credit_journal')
            state.update(attempts={},permits={})
        attempts,permits=state['attempts'],state['permits']
        if (not isinstance(attempts,dict) or len(attempts)>MAX_HOLDS
                or not isinstance(permits,dict) or len(permits)>MAX_HOLDS):
            raise ValueError('invalid_credit_history')
        for key, row in attempts.items():
            validate_attempt(key,row)
            if ((key in state['holds']) != (row['state'] in {'possible_send','uncertain'})
                    or (key in state['holds'] and row['units']!=state['holds'][key])):
                raise ValueError('invalid_credit_hold')
        if any(len(key)==32 and key not in attempts for key in state['holds']):
            raise ValueError('orphan_credit_hold')
        if any(not _HEX.fullmatch(key) or not isinstance(blocker,str)
                or blocker not in attempts and blocker not in state['holds'] for key,blocker in permits.items()):
            raise ValueError('invalid_credit_permit')
    return accounts
