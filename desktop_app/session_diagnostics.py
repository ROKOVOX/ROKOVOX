"""Bounded best-effort diagnostics; never performs disk I/O on producers."""
import collections,json,os,queue,threading,time
from itertools import islice
from pathlib import Path

MAX_RECORD_FIELDS = 64
# Keep the fields used to identify, correlate and trace a cue before optional detail.
CUE_REQUIRED_FIELDS = (
    'number', 'appearance_id', 'speaker', 'speaker_key', 'cache_key',
    'cache_mode', 'cache_hit', 'cache_speaker_type', 'cache_lookup_s', 'estimated_characters_saved',
    'tts_model', 'voice_id', 'persistent_turn', 'provider_called', 'source', 'audio_source',
    'status', 'scheduler_status', 'priority', 'skip_reason', 'tts_safe_error_code', 'tts_request_stage',
    'frame_received_s', 'ocr_first_seen_s', 'ocr_stable_s', 'committed_s', 'scheduler_submitted_s',
    'tts_worker_start_s', 'tts_request_start_s', 'tts_first_pcm_s', 'tts_complete_s',
    'audio_playback_start_s', 'audio_playback_end_s', 'total_lag_s', 'played_samples', 'partially_played',
    'ocr_text', 'tts_text',
)


def bounded_cue(row, clean):
    fields = {key: row[key] for key in CUE_REQUIRED_FIELDS if key in row}
    fields.update(row)
    if len(fields) > MAX_RECORD_FIELDS:
        fields = dict(islice(fields.items(), MAX_RECORD_FIELDS - 1))
        fields['_truncated'] = True
    return bounded(fields, clean)


def bounded(value,clean,budget=None):
    budget=budget if budget is not None else [128,16384]
    if budget[0]<=0 or budget[1]<=0:return '[TRUNCATED]'
    budget[0]-=1
    if isinstance(value,str):
        limit=min(2048,budget[1]);text=clean(value[:limit]);budget[1]-=len(text)
        if len(value)>limit:text+='[TRUNCATED]'
        return text
    if isinstance(value,dict):
        result={}
        for k,v in islice(value.items(), MAX_RECORD_FIELDS):
            if budget[0]<=0 or budget[1]<=0:result['_truncated']=True;break
            result[str(k)[:64]]='[REDACTED]' if any(s in str(k).lower() for s in ('secret','password','api_key','api-key','authorization','credential','token')) else bounded(v,clean,budget)
        return result
    if isinstance(value,(list,tuple)):
        result=[]
        for v in value[:64]:
            if budget[0]<=0 or budget[1]<=0:break
            result.append(bounded(v,clean,budget))
        if len(result)<len(value):result.append('[TRUNCATED]')
        return result
    if value is None or isinstance(value,(bool,int,float)):return value
    return type(value).__name__

class SessionDiagnostics:
    def __init__(self,folder,session_id,clean,*,capacity=512,segment_bytes=4*1024*1024,segments=4):
        if capacity<1 or segment_bytes<256 or segments<2:raise ValueError('invalid_diagnostic_limits')
        self.folder=Path(folder);self.session_id=session_id;self.clean=clean
        self.queue=queue.Queue(capacity);self.segment_bytes=segment_bytes;self.segments=segments
        self.lock=threading.Lock();self.done=threading.Event();self.disabled=False
        self.counts=collections.Counter();self.dropped=0;self.written=0;self.high_water=0
        self.errors=collections.deque(maxlen=8);self.warning=None;self.closed=False
        self.rotations=0
        self.metadata=None;self.final_state=None;self.last_health=None;self.stop_requested=None
        self.pruned_sessions=0
        self.worker=threading.Thread(target=self._run,name='session-diagnostics',daemon=True);self.worker.start()
    def submit(self,record):
        record=bounded(dict(record,session_id=self.session_id,clock='session_monotonic_seconds'),self.clean)
        with self.lock:
            kind=record.get('kind','unknown')
            self.counts[kind if kind in self.counts or len(self.counts)<64 else 'other']+=1
            if kind=='session_identity':self.metadata=record
            if kind=='session_end':self.final_state=record
            if kind=='stop_requested':self.stop_requested=record
            if kind=='frame_health':self.last_health=record
            if kind in ('error','startup_exception') or record.get('status') in ('failure','manual_action_required'):
                self.errors.append(record)
            if self.disabled or self.closed:self.dropped+=1;return
            try:self.queue.put_nowait(record)
            except queue.Full:self.dropped+=1
            self.high_water=max(self.high_water,self.queue.qsize())
    def snapshot(self):
        with self.lock:return dict(session_id=self.session_id,counts=dict(self.counts),dropped_events=self.dropped,
            metadata=self.metadata,final_state=self.final_state,last_frame_health=self.last_health,
            stop_requested=self.stop_requested,
            pruned_sessions=self.pruned_sessions,
            written_events=self.written,queue_high_water=self.high_water,queue_capacity=self.queue.maxsize,
            warning=self.warning,recent_errors=list(self.errors),writer_alive=self.worker.is_alive(),
            jsonl_limit_bytes=self.segment_bytes*self.segments,rotations=self.rotations,history_truncated=self.rotations>0,
            complete=self.closed and not self.dropped and not self.warning)
    def _save_summary(self,final=False):
        target=self.folder/'session-summary.json';temp=target.with_suffix('.tmp')
        data=self.snapshot()
        if final:data['writer_alive']=False
        temp.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8');os.replace(temp,target)
    def _run(self):
        handle=None;size=0;last=0
        try:
            # Prune diagnostic logs only, never cache, media or user profiles.
            previous=sorted(self.folder.parent.glob('*/runtime*.jsonl'),key=lambda p:p.stat().st_mtime,reverse=True)
            total=0
            for p in previous:
                total+=p.stat().st_size
                if total>128*1024*1024:p.unlink()
            owned=[]
            for p in self.folder.parent.glob('*/session-summary.json'):
                try:
                    if json.loads(p.read_text('utf-8')).get('metadata',{}).get('diagnostics_version') in {'R1.2','R1.3'}:owned.append(p)
                except (OSError,ValueError,AttributeError):pass
            for p in sorted(owned,key=lambda p:p.stat().st_mtime,reverse=True)[7:]:
                for name in ('session-summary.json','resource-summary.json','cues.json','tts-cues.json','tts-voice-summary.json','scope.json','scheduler.json','audio_recording.json','audio_timing.json','live_output.wav','live_output_tail.wav'):
                    target=p.parent/name
                    if target.exists():target.unlink()
                self.pruned_sessions+=1
            handle=(self.folder/'runtime.jsonl').open('w',encoding='utf-8')
            while not self.done.is_set() or not self.queue.empty():
                try:record=self.queue.get(timeout=.1)
                except queue.Empty:record=None
                if record is not None:
                    line=json.dumps(record,ensure_ascii=False)+'\n';length=len(line.encode('utf-8'))
                    if length>self.segment_bytes:
                        line=json.dumps(dict(session_id=self.session_id,kind=record.get('kind'),time_s=record.get('time_s'),record_truncated=True))+'\n'
                        length=len(line.encode('utf-8'))
                    if size+length>self.segment_bytes:
                        self.rotations+=1
                        handle.close()
                        for n in range(self.segments-1,0,-1):
                            src=self.folder/('runtime.jsonl' if n==1 else f'runtime.{n-1}.jsonl')
                            dst=self.folder/f'runtime.{n}.jsonl'
                            if src.exists():os.replace(src,dst)
                        handle=(self.folder/'runtime.jsonl').open('w',encoding='utf-8');size=0
                    handle.write(line);size+=length
                    with self.lock:self.written+=1
                if time.monotonic()-last>=5:
                    handle.flush();self._save_summary();last=time.monotonic()
        except Exception:
            with self.lock:self.disabled=True;self.warning='diagnostic_disk_error';self.dropped+=self.queue.qsize()
            while not self.queue.empty():
                try:self.queue.get_nowait()
                except queue.Empty:break
        finally:
            try:
                if handle:handle.close()
                self._save_summary(final=True)
            except Exception:pass
    def close(self):
        with self.lock:self.closed=True
        self.done.set();self.worker.join(3)
        if self.worker.is_alive():
            with self.lock:self.warning='diagnostic_close_timeout'
