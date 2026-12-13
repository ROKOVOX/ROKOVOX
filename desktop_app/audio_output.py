"""Output selection and an explicit local test signal; never reroute live audio."""
import hashlib
import sounddevice as sd


def play_test(selected, cancel):
    """Quiet 400 ms tone on the staged selection, outside the live PCM path."""
    import numpy as np
    device = resolve(selected['name'], selected.get('hostapi'))
    if cancel.is_set():
        return
    rate = 24000
    t = np.arange(int(rate * .4)) / rate
    envelope = np.minimum(1, np.minimum(t / .02, (.4 - t) / .02))
    signal = (.1 * np.sin(2 * np.pi * 660 * t) * envelope).astype('float32')
    try:
        with sd.OutputStream(device=device, samplerate=rate, channels=1, dtype='float32') as stream:
            for start in range(0, len(signal), 480):
                if cancel.is_set():
                    stream.abort()
                    return
                stream.write(signal[start:start + 480])
    except Exception as exc:
        raise OutputSelectionError('audio_output_open_failed', selected['name']) from exc

SYSTEM_DEFAULT = '__system_default__'
SYSTEM_LABEL = 'Системное устройство Windows'
ALIASES = {'Microsoft Sound Mapper - Output','Переназначение звуковых устр. - Output',
           'Primary Sound Driver','Первичный звуковой драйвер'}


class OutputSelectionError(ValueError):
    def __init__(self, reason, name=''):
        self.reason = reason
        message = {'audio_output_missing':f'Аудиовыход «{name}» недоступен. Подключите устройство или выберите другой выход в настройках.',
                   'audio_output_ambiguous':f'Найдено несколько выходов «{name}». Выберите системное устройство Windows или другой однозначный выход.',
                   'audio_default_missing':'Системный аудиовыход Windows недоступен. Подключите устройство и обновите список.',
                   'audio_output_open_failed':f'Не удалось открыть аудиовыход «{name}». Проверьте подключение и выберите другой выход в настройках.'}
        super().__init__(message[reason])


def selection(config):
    return dict(name=config.get('audio_output_device',SYSTEM_DEFAULT),
                hostapi=config.get('audio_output_hostapi') or None)


def resolve(name, hostapi=None):
    devices=sd.query_devices()
    default=sd.default.device[1]
    if name==SYSTEM_DEFAULT:
        if not isinstance(default,int) or not 0<=default<len(devices) or devices[default]['max_output_channels']<=0:
            raise OutputSelectionError('audio_default_missing')
        return default
    apis=sd.query_hostapis() if hostapi else None
    matches=[i for i,d in enumerate(devices) if d['max_output_channels']>0 and d['name']==name
             and (not hostapi or apis[d['hostapi']]['name']==hostapi)]
    if not matches:raise OutputSelectionError('audio_output_missing',name)
    if hostapi and len(matches)!=1:raise OutputSelectionError('audio_output_ambiguous',name)
    # Retain the exact previous resolver semantics for old name-only configs.
    return default if default in matches else matches[0]


def choices():
    apis=sd.query_hostapis();groups={}
    for i,d in enumerate(sd.query_devices()):
        if d['max_output_channels']>0 and d['name'] not in ALIASES:
            groups.setdefault(d['name'],[]).append(dict(name=d['name'],hostapi=apis[d['hostapi']]['name']))
    # MME truncates names. Merge only a unique long-name counterpart; ambiguous
    # prefixes remain separate, never guess which physical device is intended.
    for name in list(groups):
        if len(name)>=31 and all(d['hostapi']=='MME' for d in groups[name]):
            targets=[n for n in groups if n!=name and n.startswith(name)]
            if len(targets)==1:
                groups[targets[0]].extend(groups.pop(name))
    rank={'Windows WASAPI':0,'Windows DirectSound':1,'MME':2}
    result=[]
    for name,entries in sorted(groups.items()):
        best=min(entries,key=lambda d:(rank.get(d['hostapi'],3),d['hostapi']))
        ambiguous=sum(d==best for d in entries)>1
        result.append(dict(label=name+(' — неоднозначное имя' if ambiguous else ''),
            name=best['name'],hostapi=best['hostapi'],aliases=[d['name'] for d in entries],
            bindings=entries,available=not ambiguous))
    return result


def refresh_catalog():
    """Idle-only refresh: PortAudio caches Windows endpoints at initialization.

    The GUI must prohibit this while a session or device probe is running.
    Never use it on the audio callback or as an automatic device fallback.
    """
    if sd._initialized > 1:
        raise RuntimeError('Не удалось безопасно обновить аудиоустройства: аудиобиблиотека занята.')
    if sd._initialized:
        sd._terminate()
    sd._initialize()
    return choices()


def diagnostic_selection(config):
    s=selection(config)
    return dict(selected_output=s['name'],selected_output_sha256=hashlib.sha256(s['name'].encode()).hexdigest(),
                selected_hostapi=s['hostapi'],output_selection_mode='system_default' if s['name']==SYSTEM_DEFAULT else 'named')


def opened_details(stream):
    """Best-effort diagnostics of the actual stream, never affect playback."""
    device=getattr(stream,'device',None)
    if type(device) is not int:return dict(availability='NOT_AVAILABLE')
    try:
        info=sd.query_devices(device,'output');api=sd.query_hostapis(info['hostapi'])['name']
        return dict(portaudio_device=device,effective_output=info['name'],effective_hostapi=api,
            effective_output_sha256=hashlib.sha256(info['name'].encode()).hexdigest())
    except Exception:return dict(availability='NOT_AVAILABLE')
