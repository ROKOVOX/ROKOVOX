"""Active UI notices. The session journal remains the history of failures."""

from .tts_recovery import TRANSIENT

TEMPORARY_MESSAGE = ('Временный сбой синтеза. Сессия продолжается, некоторые реплики могут быть пропущены. '
                     'Подключение проверяется автоматически. Вмешательство не требуется.')
LOCAL_AUDIO_STAGES = {'pcm_delivery', 'stream_observer'}
LOCAL_AUDIO_MESSAGE = ('Не удалось обработать звук отдельной реплики. Сессия продолжается. '
                       'Если ошибка повторяется, проверьте настройки звука и журнал.')
MANUAL_ACTIONS = {
    'authentication': 'ElevenLabs отклонил ключ или права доступа. Проверьте ключ и разрешение на синтез',
    'entitlement': 'ElevenLabs отказал в доступе к модели или голосу. Проверьте доступ в аккаунте',
    'budget': 'Проверка расходов отклонила запрос. Проверьте лимиты и диагностику',
    'quota': 'ElevenLabs сообщил об исчерпании квоты. Проверьте баланс',
}


def _route(item):
    kind = item.get('tts_route')
    if kind in ('one_shot', 'http_stream'):
        return kind, None
    slot = item.get('route_slot')
    return (kind, slot) if kind == 'persistent' and type(slot) is int else None


class ActiveNotices:
    def __init__(self):
        self.blocking = ''
        self.temporary = {}
        self.pending = {}

    def transport_diagnostic(self, item):
        route = _route(item)
        diagnostics = item.get('diagnostics', {})
        code = diagnostics.get('safe_error_code')
        number = item.get('number')
        if type(number) is not int:
            return
        self.pending.pop(number, None)
        if (route and code in TRANSIENT
                and diagnostics.get('exception_stage') not in LOCAL_AUDIO_STAGES):
            self.pending[number] = route, code
            if len(self.pending) > 64:
                self.pending.pop(next(iter(self.pending)))

    def _temporary(self, route, item, message):
        self.temporary.pop(route, None)
        self.temporary[route] = item.get('number'), item.get('time_s', 0), message

    def error(self, item):
        message = item['message']
        candidate = self.pending.pop(item.get('number'), None)
        if candidate and message.endswith('TurboError: ' + candidate[1]):
            self._temporary(candidate[0], item, TEMPORARY_MESSAGE)
        else:
            return ('Не удалось озвучить реплику. Сессия продолжается. '
                    'Если сбой повторяется, проверьте журнал диагностики.')

    def recovery(self, item):
        route = _route(item)
        status, reason = item.get('status'), item.get('reason')
        message = item.get('actionable_message')
        if (route and status == 'success' and reason == 'confirmed_provider_complete'
                and item.get('state', 'CLOSED') == 'CLOSED' and not item.get('manual_action')):
            if notice := self.temporary.get(route):
                failure_number, failure_time, _ = notice
                number = item.get('number')
                if (item.get('time_s', failure_time) >= failure_time
                        and (failure_number is None or type(number) is int and number >= failure_number)):
                    del self.temporary[route]
        elif status in ('failure', 'dropped') and reason == 'transient':
            if item.get('exception_stage') in LOCAL_AUDIO_STAGES:
                return LOCAL_AUDIO_MESSAGE
            if route:
                self._temporary(route, item, TEMPORARY_MESSAGE)
            else:
                return TEMPORARY_MESSAGE
        elif status != 'credit_rejected' and (message or item.get('manual_action') or status == 'manual_action_required'):
            action = MANUAL_ACTIONS.get(reason, 'Сбой синтеза ElevenLabs. Проверьте настройки и журнал диагностики')
            self.blocking = f'Новые запросы синтеза приостановлены. Захват продолжается. {action}, затем запустите сессию заново.'

    @property
    def message(self):
        if self.blocking:
            return self.blocking
        return self.temporary[next(reversed(self.temporary))][2] if self.temporary else ''
