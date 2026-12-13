"""Low-frequency diagnostic OS polling, isolated from audio/OCR callbacks."""
import collections,json,os,threading,time
from pathlib import Path
NA='NOT_AVAILABLE'

def process_metrics():
    result=dict(rss_bytes=NA,threads=NA,handles=NA,process_uptime_s=NA)
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes as w
        k=ctypes.WinDLL('kernel32',use_last_error=True)
        h=w.HANDLE(-1)
        class Memory(ctypes.Structure):
            _fields_=[('cb',w.DWORD),('PageFaultCount',w.DWORD)]+[(n,ctypes.c_size_t) for n in ('PeakWorkingSetSize','WorkingSetSize','QuotaPeakPagedPoolUsage','QuotaPagedPoolUsage','QuotaPeakNonPagedPoolUsage','QuotaNonPagedPoolUsage','PagefileUsage','PeakPagefileUsage')]
        m=Memory();m.cb=ctypes.sizeof(m)
        if ctypes.WinDLL('psapi').GetProcessMemoryInfo(h,ctypes.byref(m),m.cb):result['rss_bytes']=m.WorkingSetSize
        count=w.DWORD()
        if k.GetProcessHandleCount(h,ctypes.byref(count)):result['handles']=count.value
        times=[w.FILETIME() for _ in range(4)]
        if k.GetProcessTimes(h,*[ctypes.byref(t) for t in times]):
            creation=((times[0].dwHighDateTime<<32)|times[0].dwLowDateTime)/1e7-11644473600
            result['process_uptime_s']=max(0,time.time()-creation)
        class ThreadEntry(ctypes.Structure):
            _fields_=[('size',w.DWORD),('usage',w.DWORD),('id',w.DWORD),('owner',w.DWORD),('base',w.LONG),('delta',w.LONG),('flags',w.DWORD)]
        k.CreateToolhelp32Snapshot.restype=w.HANDLE
        snapshot=k.CreateToolhelp32Snapshot(4,0)
        if snapshot!=w.HANDLE(-1).value:
            entry=ThreadEntry();entry.size=ctypes.sizeof(entry);n=0
            try:
                ok=k.Thread32First(w.HANDLE(snapshot),ctypes.byref(entry))
                while ok:
                    n+=entry.owner==os.getpid();ok=k.Thread32Next(w.HANDLE(snapshot),ctypes.byref(entry))
                if n:result['threads']=n
            finally:k.CloseHandle(w.HANDLE(snapshot))
    else:
        try:
            data=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
            result.update(rss_bytes=int(data['VmRSS'].split()[0])*1024,threads=int(data['Threads']))
        except (OSError,ValueError,KeyError):pass
    return result

class ResourceMonitor:
    def __init__(self,folder,emit,context,*,interval=5,metrics=process_metrics):
        self.folder=Path(folder);self.emit=emit;self.context=context;self.interval=interval;self.metrics=metrics
        self.done=threading.Event();self.history=collections.deque(maxlen=120);self.warnings=collections.deque(maxlen=32)
        self.peaks={};self.samples=0;self.last_frame=None;self.started=time.monotonic()
        self.last_cpu=time.process_time();self.last_wall=self.started;self.warned={};self.saturation=0;self.previous_dropped=0
        self.capture_started_s=None
        self.close_warning=None
        self.thread=threading.Thread(target=self._run,name='resource-monitor',daemon=True)
    def start(self):self.thread.start()
    def capture_started(self):self.capture_started_s=time.monotonic()
    def frame(self):
        self.last_frame=time.monotonic()  # no OS poll or disk access
        if self.capture_started_s is None:self.capture_started_s=self.last_frame
    def warn(self,code,now):
        if now-self.warned.get(code,-1e20)<60:return
        self.warned[code]=now;self.warnings.append(dict(code=code,monitor_s=now-self.started))
        self.emit('resource_warning',code=code)
    def sample(self):
        now=time.monotonic();cpu=time.process_time()
        try:data=self.metrics()
        except Exception:data=dict(rss_bytes=NA,threads=NA,handles=NA,process_uptime_s=NA)
        data.update(cpu_percent=100*(cpu-self.last_cpu)/(now-self.last_wall) if now>self.last_wall else NA,
            monitor_uptime_s=now-self.started,cpu_basis='percent of one core; interval process_time/monotonic')
        self.last_cpu=cpu;self.last_wall=now
        try:data.update(self.context())
        except Exception:data['runtime_context']=NA
        gap=now-(self.last_frame if self.last_frame is not None else self.capture_started_s) if self.capture_started_s is not None else None
        data.update(no_frame_s=gap if gap is not None else NA,capture_state='WAITING' if gap is None else 'NO_FRAME' if gap>=15 else 'FRAME_RECENT' if self.last_frame else 'WAITING')
        self.samples+=1;self.history.append(data)
        for key in ('rss_bytes','threads','handles','cpu_percent','active_jobs','backlog_age_s','diagnostic_queue'):
            if type(data.get(key)) in (float,int):self.peaks[key]=max(self.peaks.get(key,0),data[key])
        if gap is not None and gap>=15:self.warn('prolonged_no_frame',now)
        if type(data.get('active_jobs')) is int and data['active_jobs']>=20:self.warn('large_active_backlog',now)
        dropped=data.get('dropped_events',0);self.saturation=self.saturation+1 if dropped>self.previous_dropped else 0;self.previous_dropped=dropped
        if self.saturation>=3:self.warn('logging_saturation',now)
        recent=list(self.history)[-6:]
        rss=[r.get('rss_bytes') for r in recent]
        if len(rss)==6 and all(type(v) is int for v in rss) and all(b>a for a,b in zip(rss,rss[1:])) and rss[-1]-rss[0]>=64*1024*1024:
            self.warn('sustained_memory_growth',now)
        if any(data.get(k)==NA for k in ('rss_bytes','threads','handles','process_uptime_s')):self.warn('resource_metric_unavailable',now)
        self.emit('resource_sample',**data)
        self.save()
        return data
    def summary(self):
        return dict(schema_version=1,samples=self.samples,interval_s=self.interval,history_limit=120,recent=list(self.history),
            peaks=dict(self.peaks),warnings=list(self.warnings),close_warning=self.close_warning,
            complete=self.done.is_set() and not self.thread.is_alive())
    def save(self):
        try:
            p=self.folder/'resource-summary.json';tmp=p.with_suffix('.tmp')
            tmp.write_text(json.dumps(self.summary()),encoding='utf-8');os.replace(tmp,p)
        except OSError:self.warn('resource_checkpoint_failed',time.monotonic())
    def _run(self):
        while not self.done.wait(self.interval):
            try:self.sample()
            except Exception:pass  # diagnostics must never terminate playback
    def close(self):
        self.done.set()
        if self.thread.ident is not None:self.thread.join(2)
        if self.thread.is_alive():self.close_warning='resource_monitor_close_timeout'
        if not self.thread.is_alive():self.save()
