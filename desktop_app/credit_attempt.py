"""Schema of archived R1 TTS attempts, used only for reading legacy state."""

import math
import re

HEX = re.compile('[0-9a-f]{64}')
STATES = {'possible_send', 'uncertain', 'completed', 'wav_verified', 'unsubmitted'}

def validate_attempt(identifier, row):
    keys={'session','speaker','named','appearance','cue','model','voice','exact',
          'text','params','persistent','dialogue','state','units','cache'}
    if (not re.fullmatch('[0-9a-f]{32}',identifier) or not isinstance(row,dict)
            or set(row)!=keys or type(row['named']) is not bool
            or type(row['persistent']) is not bool or not isinstance(row['params'],dict)
            or set(row['params'])-{'speed','stability','similarity_boost','style','use_speaker_boost'}
            or any(type(value) not in (float,int,bool) or not math.isfinite(value)
                   for value in row['params'].values())
            or type(row['cue']) is not int or row['cue']<1
            or (row['appearance'] is not None and (type(row['appearance']) is not int or row['appearance']<1))
            or type(row['units']) is not int or row['units']<1 or row['state'] not in STATES
            or any(not isinstance(row[k],str) or not re.fullmatch('[a-zA-Z0-9_:@.-]{1,128}',row[k])
                   for k in ('session','speaker','model','voice'))
            or any(not isinstance(row[k],str) or not HEX.fullmatch(row[k]) for k in ('exact','text','dialogue'))
            or (row['cache'] is not None and (not isinstance(row['cache'],str) or not HEX.fullmatch(row['cache'])))
            or (row['state']=='wav_verified') != (row['cache'] is not None)):
        raise ValueError('invalid_credit_attempt')
