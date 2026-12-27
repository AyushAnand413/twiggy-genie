export async function dictate(context, signal, hint, setStop, canvas) {
  signal.throwIfAborted();
  const stream = await navigator.mediaDevices.getUserMedia({audio: true});
  let timer, frame, source, clip;
  try {
    signal.throwIfAborted();
    const recorder = new MediaRecorder(stream);
    const stop = () => {
      if (recorder.state === "recording") recorder.stop();
    };
    signal.addEventListener("abort", stop, {once:true});
    setStop(stop);
    hint("Listening... Tap to stop (15 seconds max).");
    const analyser = context.createAnalyser();
    source = context.createMediaStreamSource(stream);
    source.connect(analyser);
    const points = new Float32Array(analyser.fftSize);
    const pen = canvas.getContext("2d");
    canvas.hidden = false;
    let lastSound = 0;
    function draw(now) {
      analyser.getFloatTimeDomainData(points);
      const rms = Math.sqrt(points.reduce((sum,x) => sum + x*x, 0) / points.length);
      if (rms > 0.018) lastSound = now;
      if (lastSound && now - lastSound > 1500) return stop();
      pen.clearRect(0,0,canvas.width,canvas.height);
      pen.beginPath();
      pen.strokeStyle = "#b63108";
      for (let i=0; i<canvas.width; i++)
        pen.lineTo(i, 14 + points[i*4]*55);
      pen.stroke();
      frame = requestAnimationFrame(draw);
    }
    clip = await new Promise((resolve,reject) => {
      const chunks = [];
      recorder.ondataavailable = e => chunks.push(e.data);
      recorder.onerror = reject;
      recorder.onstop = () => resolve(new Blob(chunks));
      recorder.start();
      timer = setTimeout(stop,15000);
      frame = requestAnimationFrame(draw);
    });
  } finally {
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    canvas.hidden = true;
    source?.disconnect();
    stream.getTracks().forEach(track => track.stop());
  }
  signal.throwIfAborted();
  setStop(null);
  if (!clip.size || clip.size > 5000000) return;
  hint("Transcribing... Tap the mic to cancel.");
  const offline = new OfflineAudioContext(1,1,16000);
  const buffer = await offline.decodeAudioData(await clip.arrayBuffer());
  const samples = buffer.getChannelData(0).subarray(0, 15*16000);
  signal.throwIfAborted();
  if (!samples.some(x => Math.abs(x) > 0.005)) return;
  return Int16Array.from(samples, x => Math.max(-1,Math.min(1,x))*32767);
}
