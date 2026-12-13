"""Credit settings for live sessions and historical reserve configurations."""
KEY='elevenlabs_credit_reserve'
LIMIT_KEY = 'elevenlabs_session_credit_limit'

CREDIT_MESSAGES = {
    'credit_balance_unavailable': 'Не удалось подтвердить баланс по ответу ElevenLabs. Платная озвучка приостановлена.',
    'credit_backup_unavailable': 'Не удалось сохранить копию журнала предыдущей версии. Оригинал сохранён.',
    'credit_journal_unavailable': 'Не удалось проверить или сохранить журнал кредитов. Платный запрос остановлен.',
    'credit_journal_capacity': 'Достигнут предел неразрешённых резервов. Проверьте журнал кредитов.',
    'credit_snapshot_conflict': 'Проверки баланса пересеклись. Повторите запуск.',
    'credit_input_reserved': 'В журнале есть совпадающая отправка. Автоматический платный повтор пропущен.',
    'credit_admission_failed': 'Внутренняя проверка кредитов отклонила запрос до отправки.',
    'verified_credit_exhausted': 'По данным ElevenLabs, доступные кредиты закончились.',
    'verified_credit_reserve': 'Проверенного остатка ElevenLabs недостаточно для запроса с сохранением резерва.',
    'estimated_credit_reserve': 'Расчётный остаток с учётом локальных резервов не позволяет отправить реплику. Это внутренняя оценка.',
    'session_credit_limit': 'Достигнут лимит расхода кредитов на эту сессию.',
    'session_character_cap': 'Достигнут настроенный лимит новых символов на сессию.',
    'tts_request_too_long': 'Реплика превышает допустимый размер одного запроса.',
}

def credit_reserve(config):
    value=config.get(KEY,60000)
    if type(value) is not int or value<0:
        raise ValueError('Неснижаемый остаток кредитов ElevenLabs: требуется целое число от 0')
    return value

def parse_reserve(text):
    text=text.strip()
    if not text or any(c not in '0123456789' for c in text):
        raise ValueError('Неснижаемый остаток кредитов ElevenLabs: требуется целое число от 0')
    return credit_reserve({KEY:int(text)})


def credit_limit(config):
    value = config.get(LIMIT_KEY, 0)
    if type(value) is not int or value < 0:
        raise ValueError('Лимит расхода кредитов ElevenLabs: требуется целое число от 0')
    return value


def parse_limit(text):
    text = text.strip()
    if not text.isascii() or not text.isdecimal():
        raise ValueError('Лимит расхода кредитов ElevenLabs: требуется целое число от 0')
    return credit_limit({LIMIT_KEY: int(text)})
