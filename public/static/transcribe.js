// Load inside the running worker so the page can keep its self-only script policy.
let model;

self.onmessage = async ({data}) => {
  try {
    const { env, pipeline } = await import("https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.8.1/dist/transformers.min.js");
    env.allowLocalModels = false;
    env.backends.onnx.wasm.numThreads = 1;
    model ??= await pipeline("automatic-speech-recognition", "onnx-community/whisper-tiny.en", {
      device: "wasm", dtype: "q8",
      progress_callback: event => {
        if (event.status === "progress" && event.total > 1000000)
          postMessage({status: "Loading " + (event.file.includes("encoder") ? "encoder" : "decoder") + " " + Math.floor(event.progress) + "%"});
      },
    });
    postMessage({status: "Transcribing locally..."});
    const result = await model(data, {max_new_tokens: 96});
    postMessage({text: result.text.trim()});
  } catch (error) {
    console.error("Whisper could not process this recording",error.name);
    postMessage({error:true});
  }
};
