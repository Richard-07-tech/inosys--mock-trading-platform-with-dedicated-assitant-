/**
 * pcm-processor.js — AudioWorkletProcessor that converts Float32 mic audio
 * to 16-bit signed linear PCM (linear16) for Deepgram live STT.
 * Served as a same-origin static file so it complies with strict CSP (script-src 'self').
 */
class PCMProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0]?.[0];
    if (ch) {
      const i16 = new Int16Array(ch.length);
      for (let i = 0; i < ch.length; i++) {
        const s = Math.max(-1, Math.min(1, ch[i]));
        i16[i] = s < 0 ? s * 32768 : s * 32767;
      }
      this.port.postMessage(i16.buffer, [i16.buffer]);
    }
    return true;
  }
}

registerProcessor('pcm-processor', PCMProcessor);
