let worker;

function transcribe(samples, signal, hint) {
  return new Promise((resolve, reject) => {
    worker ??= new Worker(new URL("./transcribe.js", import.meta.url), { type: "module" });
    let timeout = setTimeout(fail, 120000);
    function cleanup() {
      clearTimeout(timeout);
      signal.removeEventListener("abort", fail);
      worker.onmessage = worker.onerror = null;
    }
    function fail() {
      cleanup();
      worker.terminate();
      worker = null;
      reject(new Error("Transcription interrupted"));
    }
    signal.addEventListener("abort", fail);
    worker.onerror = fail;
    worker.onmessage = ({data}) => {
      if (data.error) return fail();
      if (data.status) {
        clearTimeout(timeout);
        timeout = setTimeout(fail, 120000);
        return hint(data.status);
      }
      cleanup();
      resolve(data.text);
    };
    hint("Loading Whisper on this device. First use may take a minute...");
    worker.postMessage(samples, [samples.buffer]);
  });
}

export async function dictate(signal, hint, setStop) {
  signal.throwIfAborted();
  const stream = await navigator.mediaDevices.getUserMedia({audio: true});
  let timer, clip;
  try {
    signal.throwIfAborted();
    const recorder = new MediaRecorder(stream);
    const stop = () => {
      if (recorder.state === "recording") recorder.stop();
    };
    signal.addEventListener("abort", stop, {once:true});
    setStop(stop);
    hint("Listening... Tap the mic to stop (20 seconds max).");
    clip = await new Promise((resolve, reject) => {
      const chunks = [];
      recorder.ondataavailable = e => chunks.push(e.data);
      recorder.onerror = reject;
      recorder.onstop = () => resolve(new Blob(chunks));
      recorder.start();
      timer = setTimeout(stop, 20000);
    });
  } finally {
    clearTimeout(timer);
    stream.getTracks().forEach(track => track.stop());
  }
  signal.throwIfAborted();
  setStop(() => {});
  if (!clip.size || clip.size > 5000000) return "";
  const context = new OfflineAudioContext(1, 1, 16000);
  const buffer = await context.decodeAudioData(await clip.arrayBuffer());
  const samples = buffer.getChannelData(0);
  signal.throwIfAborted();
  if (buffer.duration > 22 || !samples.some(x => Math.abs(x) > 0.005)) return "";
  return transcribe(samples, signal, hint);
}
