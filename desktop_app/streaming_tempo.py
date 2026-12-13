"""Bounded per-cue Rubber Band bridge. No provider/cache ownership."""
import collections,queue,subprocess,threading,time
import numpy as np
from live_e2e.tempo_decision import predict,playback_speed,Prediction,Observation
from .dialogue import SynthesisCancelled
from .character_playback import BOOST_STEPS


class TempoError(RuntimeError):pass


def effective_speed(personal_percent, adaptive_multiplier):
    adaptive_percent = round((adaptive_multiplier - 1.0) * 100)
    return (100 + max(personal_percent, adaptive_percent)) / 100


def command(exe,speed,*,preserve_short_tail=False):
    effect=f'rubberband=tempo={speed}:pitch=1.0'
    if preserve_short_tail:
        # FFmpeg's default Rubber Band window drops part of short speech clips.
        effect+=':window=long'
    return [str(exe),'-hide_banner','-loglevel','error','-nostdin','-probesize','32',
        '-analyzeduration','0','-f','s16le','-ar','24000','-ac','1','-i','pipe:0',
        '-af',effect,'-flush_packets','1','-f','f32le','pipe:1']


class WarmTempo:
    def __init__(self,resolve,stop):
        self.ready=threading.Event();self.stop=stop;self.proc=None;self.exe=None
        self.thread=threading.Thread(target=self._run,args=(resolve,),name='tempo-warm')
        self.thread.start()
    def _run(self,resolve):
        try:
            self.exe=resolve()
            if self.stop.is_set():return
            self.proc=subprocess.Popen(command(self.exe,1.15),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            output,_=self.proc.communicate(b'\0'*4800,timeout=2)
            if self.proc.returncode==0 and output and not self.stop.is_set():self.ready.set()
        except Exception:pass
        finally:
            if self.proc and self.proc.poll() is None:self.proc.kill();self.proc.wait()
    def close(self):
        if self.proc and self.proc.poll() is None:
            try:self.proc.kill()
            except OSError:pass
        self.thread.join(3)
        if self.thread.is_alive():raise TempoError('warm_thread_not_closed')


class StreamingTempo:
    def __init__(self,exe,speed,deliver,cancel,*,process_factory=subprocess.Popen,preserve_short_tail=False):
        if speed not in tuple((100 + boost) / 100 for boost in BOOST_STEPS if boost):
            raise ValueError('unsupported_local_speed')
        self.cancel=cancel;self.deliver=deliver;self.error=None;self.delivered=False
        self.done=threading.Event();self.input=queue.Queue(8);self.threads=[]
        self.input_bytes=0;self.max_queued_bytes=0;self.output_bytes=0
        self.started=time.perf_counter();self.first_output=None
        self.producer_gap_s=0.;self.max_producer_gap_s=0.;self.available_until=None
        self.proc=process_factory(command(exe,speed,preserve_short_tail=preserve_short_tail),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,bufsize=0,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        for name,fn in [('writer',self._write),('reader',self._read),('cancel',self._watch)]:
            t=threading.Thread(target=self._guard,args=(fn,),name='tempo-'+name)
            self.threads.append(t);t.start()
    def _guard(self,fn):
        try:fn()
        except Exception:
            self.error='cancelled' if self.cancel.is_set() else 'dsp_io_failed'
            self._kill()
    def _kill(self):
        if self.proc.poll() is None:
            try:self.proc.kill()
            except OSError:pass
    def _check(self):
        if self.cancel.is_set():raise SynthesisCancelled('tempo_cancelled')
        if self.done.is_set():raise TempoError('tempo_closed')
        if self.error:raise TempoError(self.error)
    def _put(self,item):
        deadline=time.perf_counter()+2
        while True:
            self._check()
            try:self.input.put(item,timeout=.02);break
            except queue.Full:
                if time.perf_counter()>deadline:raise TempoError('tempo_backpressure_timeout')
    def feed(self,pcm):
        if len(pcm)%2:raise TempoError('unaligned_pcm')
        self.input_bytes+=len(pcm)
        if self.input_bytes>2880000:raise TempoError('tempo_input_limit')
        for start in range(0,len(pcm),32768):
            self._put(pcm[start:start+32768])
            self.max_queued_bytes=max(self.max_queued_bytes,self.input.qsize()*32768)
    def _write(self):
        while True:
            self._check()
            try:data=self.input.get(timeout=.02)
            except queue.Empty:continue
            if data is None:break
            view=memoryview(data)
            while view:
                self._check();n=self.proc.stdin.write(view)
                if not n:raise TempoError('pipe_closed')
                view=view[n:]
        self.proc.stdin.close()
    def _read(self):
        pending=b''
        while True:
            data=self.proc.stdout.read(1920)
            if not data:break
            self._check();data=pending+data;count=len(data)//4*4
            pending=data[count:]
            if not count:continue
            samples=np.frombuffer(data[:count],dtype='<f4')
            if not np.isfinite(samples).all() or np.max(np.abs(samples))>1.0001:
                raise TempoError('invalid_dsp_samples')
            pcm=np.rint(np.clip(samples,-1,1)*32767).astype('<i2').tobytes()
            self.delivered=True  # Never retry/replay after entering downstream callback.
            at=time.perf_counter()
            if self.first_output is None:self.first_output=at
            if self.available_until is None:self.available_until=at
            gap=max(0,at-self.available_until)
            self.producer_gap_s+=gap;self.max_producer_gap_s=max(self.max_producer_gap_s,gap)
            self.available_until=max(at,self.available_until)+len(pcm)/48000
            self.output_bytes+=len(pcm);self.deliver(pcm)
        if pending:raise TempoError('partial_float_sample')
    def _watch(self):
        while not self.done.wait(.01):
            if self.cancel.is_set():self.error='cancelled';self._kill();return
    def finish(self):
        try:
            self._put(None)
            deadline=time.perf_counter()+3
            for t in self.threads[:2]:
                while t.is_alive():
                    self._check()
                    if time.perf_counter()>deadline:raise TempoError('tempo_finish_timeout')
                    t.join(.02)
            self._check()
            if self.proc.wait(timeout=.5)!=0 or not self.output_bytes:raise TempoError('incomplete_dsp')
        finally:self.close()
    def close(self):
        self.done.set();self._kill()
        for t in self.threads:t.join(2)
        self.proc.wait(timeout=2)
        for p in (self.proc.stdin,self.proc.stdout):
            if not p.closed:p.close()
        if any(t.is_alive() for t in self.threads):raise TempoError('tempo_thread_leak')


class TempoSession:
    def __init__(self,warm,stop,clock,resolve=None):
        self.warm=warm;self.stop=stop;self.clock=clock
        self.resolve=resolve
        self.history=collections.deque(maxlen=64);self.lock=threading.Lock()
    def prepare(self,row):
        with self.lock:d=predict(row['tts_text'],row['voice_id'],row['tts_model'],self.clock(),tuple(self.history))
        native = d.rushed and not row.get('personal_speed_percent', 0)
        row.update(tempo_prediction_s=d.seconds,tempo_prediction_evidence=d.evidence,
            tempo_prediction_rushed=d.rushed,tempo_native_rushed=native)
        if native:row['tts_text']='[rushed] '+row['tts_text']
    def wrap(self,job,deliver,source,scheduler,*,adaptive=True):
        row=job.row;adapter=None;raw=[];total=0;original=False;speed=None
        personal=row.get('personal_speed_percent',0)
        class Cancel:
            def is_set(inner):return self.stop.is_set() or job.cancel.is_set()
        cancel=Cancel()
        def fallback(exc):
            nonlocal original
            if adapter:adapter.close()
            had_output=adapter.delivered if adapter else False
            if cancel.is_set():
                raise SynthesisCancelled('tempo_cancelled') from None
            if had_output:
                row['tempo_failure']='AFTER_DELIVERY_NO_REPLAY'
                # This cue cannot be replayed. Other cues still use the running session.
                job.cancel.set()
                raise TempoError('tempo_partial_output_stopped') from None
            row['tempo_failure']='BEFORE_DELIVERY_ORIGINAL_PCM';original=True
            row['local_tempo']=1.0
            for part in raw:deliver(part)
            raw.clear()
        def feed(pcm):
            nonlocal adapter,total,speed,original
            if cancel.is_set():raise SynthesisCancelled('tempo_cancelled')
            total+=len(pcm)
            if total>2880000:raise TempoError('tempo_raw_limit')
            if speed is None:
                backlog=0
                adaptive_speed=1.0
                if adaptive:
                    with scheduler.condition:
                        for previous in scheduler.jobs:
                            if previous is job:break
                            if previous.state in {'PLAYED','SKIPPED','ERROR','STOPPED'}:continue
                            snapshot=scheduler.engine.snapshot(previous.audio)
                            duration=(previous.samples/24000 if previous.generation_done else
                                previous.row.get('tempo_prediction_s',0)/previous.row.get('local_tempo',1))
                            backlog+=max(0,duration-snapshot['played_samples']/24000)
                    d=Prediction(row['tempo_prediction_s'],row['tempo_prediction_evidence'],
                                 row.get('tempo_prediction_rushed',row['tempo_native_rushed']))
                    adaptive_speed=playback_speed(d,backlog,native_rushed=d.rushed or row['tts_text'].startswith('[rushed] '))
                speed=effective_speed(personal,adaptive_speed)
                ready=self.warm is not None and self.warm.ready.is_set()
                if speed!=1 and not ready and not personal:
                    speed=1;row['tempo_warning']='PREWARM_NOT_READY_ORIGINAL'
                row.update(local_tempo=speed,tempo_backlog_s=backlog,tempo_frozen_s=self.clock())
                if speed!=1:
                    try:
                        exe=self.warm.exe if ready else self.resolve()
                        adapter=StreamingTempo(exe,speed,deliver,cancel,
                                               **({'preserve_short_tail':True} if personal else {}))
                    except Exception:fallback(None)
            if speed==1 or original:deliver(pcm);return
            if not adapter.delivered:raw.append(pcm)
            else:raw.clear()
            try:adapter.feed(pcm)
            except Exception:fallback(None)
        try:
            source(job,feed)
            if adapter and not original:
                try:adapter.finish()
                except Exception:fallback(None)
            row['raw_speech_duration_s']=total/48000
            with self.lock:
                self.history.append(Observation(row['voice_id'],row['tts_model'],len(row['tts_text']),total/48000,self.clock()))
        finally:
            if adapter:
                adapter.close()
                row.update(tempo_peak_input_bytes=adapter.max_queued_bytes,
                    tempo_output_bytes=adapter.output_bytes,
                    tempo_first_output_s=adapter.first_output,
                    tempo_producer_gap_s=getattr(adapter,'producer_gap_s',0),
                    tempo_max_producer_gap_s=getattr(adapter,'max_producer_gap_s',0))
