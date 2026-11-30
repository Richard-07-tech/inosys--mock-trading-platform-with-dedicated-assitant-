import { apiFetch } from './api-client.js';

let generation = 0;
let controller = null;
let audio = null;
let objectUrl = null;
let activeUtterance = null;
let finishPlayback = null;

function releaseAudio() {
  if (audio) {
    audio.pause();
    audio.removeAttribute('src');
    audio.load();
    audio = null;
  }
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl);
    objectUrl = null;
  }
}

export function stop() {
  generation += 1;
  controller?.abort();
  controller = null;
  releaseAudio();
  if (activeUtterance && 'speechSynthesis' in window) {
    window.speechSynthesis.cancel();
    activeUtterance = null;
  }
  finishPlayback?.();
  finishPlayback = null;
}

function playBrowserSpeech(text, activeGeneration, onPlaybackStart) {
  if (!('speechSynthesis' in window) || !('SpeechSynthesisUtterance' in window)) {
    return Promise.reject(new Error('Speech synthesis is unavailable.'));
  }

  return new Promise((resolve, reject) => {
    const utterance = new SpeechSynthesisUtterance(text);
    activeUtterance = utterance;
    finishPlayback = resolve;
    utterance.onstart = () => {
      if (activeGeneration === generation) onPlaybackStart?.();
    };
    utterance.onend = resolve;
    utterance.oncancel = resolve;
    utterance.onerror = (event) => {
      if (event.error === 'canceled' || event.error === 'interrupted') resolve();
      else reject(new Error('Browser speech playback failed.'));
    };
    window.speechSynthesis.speak(utterance);
  });
}

export async function speak(text, { onPlaybackStart, onFallback } = {}) {
  stop();
  const activeGeneration = generation;
  controller = new AbortController();

  try {
    const response = await apiFetch('/api/tts', {
      method: 'POST',
      body: { text },
      signal: controller.signal,
      cache: 'no-store',
    });
    const blob = await response.blob();
    if (activeGeneration !== generation) return;
    if (!blob.size || !blob.type.startsWith('audio/')) {
      throw new Error('Speech service returned invalid audio.');
    }

    objectUrl = URL.createObjectURL(blob);
    audio = new Audio(objectUrl);
    await new Promise((resolve, reject) => {
      finishPlayback = resolve;
      audio.addEventListener('playing', () => {
        if (activeGeneration === generation) onPlaybackStart?.();
      }, { once: true });
      audio.addEventListener('ended', resolve, { once: true });
      audio.addEventListener('error', () => reject(new Error('Audio playback failed.')), {
        once: true,
      });
      audio.play().catch(reject);
    });
  } catch (error) {
    if (activeGeneration !== generation || error?.name === 'AbortError') return;
    releaseAudio();
    onFallback?.();
    await playBrowserSpeech(text, activeGeneration, onPlaybackStart);
  } finally {
    if (activeGeneration === generation) {
      releaseAudio();
      controller = null;
      activeUtterance = null;
      finishPlayback = null;
    }
  }
}
