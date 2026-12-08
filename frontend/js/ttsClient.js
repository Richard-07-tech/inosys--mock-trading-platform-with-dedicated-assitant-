import { apiFetch } from './api-client.js';

let generation = 0;
const controllers = new Set();
const pendingDelays = new Set();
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
  for (const controller of controllers) controller.abort();
  controllers.clear();
  for (const cancel of [...pendingDelays]) cancel();
  releaseAudio();
  if (activeUtterance && 'speechSynthesis' in window) {
    window.speechSynthesis.cancel();
    activeUtterance = null;
  }
  finishPlayback?.();
  finishPlayback = null;
}

function delay(milliseconds, activeGeneration) {
  return new Promise((resolve, reject) => {
    let timer;
    const cancel = () => {
      clearTimeout(timer);
      pendingDelays.delete(cancel);
      reject(new DOMException('Speech was stopped.', 'AbortError'));
    };
    const finish = () => {
      pendingDelays.delete(cancel);
      if (activeGeneration !== generation) {
        cancel();
      } else resolve();
    };
    timer = setTimeout(finish, milliseconds);
    pendingDelays.add(cancel);
    if (activeGeneration !== generation) cancel();
  });
}

async function fetchAudio(text, activeGeneration) {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    if (activeGeneration !== generation) {
      throw new DOMException('Speech was stopped.', 'AbortError');
    }
    const controller = new AbortController();
    controllers.add(controller);
    try {
      const response = await apiFetch('/api/tts', {
        method: 'POST',
        body: { text },
        signal: controller.signal,
        cache: 'no-store',
      });
      const blob = await response.blob();
      if (!blob.size || !blob.type.startsWith('audio/')) {
        throw new Error('Speech service returned invalid audio.');
      }
      return blob;
    } catch (error) {
      if (
        activeGeneration !== generation
        || error?.name === 'AbortError'
      ) {
        throw error;
      }
      if (error?.status === 429 && attempt === 0) {
        await delay(800, activeGeneration);
        continue;
      }
      throw error;
    } finally {
      controllers.delete(controller);
    }
  }
  throw new Error('Speech service is temporarily unavailable.');
}

function playAudio(blob, activeGeneration, onPlaybackStart) {
  objectUrl = URL.createObjectURL(blob);
  audio = new Audio(objectUrl);

  return new Promise((resolve, reject) => {
    let settled = false;
    const settle = (error) => {
      if (settled) return;
      settled = true;
      releaseAudio();
      finishPlayback = null;
      if (error) reject(error);
      else resolve();
    };

    finishPlayback = () => settle();
    audio.addEventListener('playing', () => {
      if (activeGeneration === generation) onPlaybackStart?.();
    }, { once: true });
    audio.addEventListener('ended', () => settle(), { once: true });
    audio.addEventListener('error', () => settle(new Error('Audio playback failed.')), {
      once: true,
    });
    audio.play().catch(settle);
  });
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
      else if (event.error === 'not-allowed') {
        reject(new DOMException('Speech playback was blocked.', 'NotAllowedError'));
      }
      else reject(new Error('Browser speech playback failed.'));
    };
    window.speechSynthesis.speak(utterance);
  });
}

async function speakChunks(source, options = {}) {
  stop();
  const activeGeneration = generation;
  const onPlaybackStart = options.onPlaybackStart;
  let hasStarted = false;
  const notifyPlaybackStart = () => {
    if (activeGeneration === generation && !hasStarted) {
      hasStarted = true;
      onPlaybackStart?.();
    }
  };
  const iterator = source[Symbol.asyncIterator]?.() ?? source[Symbol.iterator]();

  const readAndPrefetch = async () => {
    const item = await iterator.next();
    if (item.done || activeGeneration !== generation) return { item };
    try {
      return { item, blob: await fetchAudio(item.value, activeGeneration) };
    } catch (error) {
      return { item, error };
    }
  };

  try {
    let pending = readAndPrefetch();
    while (activeGeneration === generation) {
      const current = await pending;
      if (current.item.done || activeGeneration !== generation) break;

      const nextPending = readAndPrefetch();
      if (current.error) {
        if (current.error?.name === 'NotAllowedError') {
          options.onAutoplayBlocked?.();
          throw current.error;
        }
        options.onFallback?.(current.error);
        if (current.error?.status === 429) options.onRateLimit?.();
        await playBrowserSpeech(current.item.value, activeGeneration, notifyPlaybackStart);
      } else {
        try {
          await playAudio(current.blob, activeGeneration, notifyPlaybackStart);
        } catch (error) {
          if (activeGeneration !== generation || error?.name === 'AbortError') {
            throw error;
          }
          if (error?.name === 'NotAllowedError') {
            options.onAutoplayBlocked?.();
            throw error;
          }
          options.onFallback?.(error);
          await playBrowserSpeech(current.item.value, activeGeneration, notifyPlaybackStart);
        }
      }
      pending = nextPending;
    }
  } finally {
    if (activeGeneration === generation) {
      releaseAudio();
      activeUtterance = null;
      finishPlayback = null;
      options.onPlaybackEnd?.();
    }
  }
}

export function speak(text, options = {}) {
  const source = [String(text ?? '').trim()].filter(Boolean);
  return speakChunks(source, options);
}

export function createSpeechQueue(options = {}) {
  const pending = [];
  let closed = false;
  let wakeReader = null;

  const iterator = {
    async next() {
      while (pending.length === 0 && !closed) {
        await new Promise((resolve) => {
          wakeReader = resolve;
        });
      }
      if (pending.length > 0) return { value: pending.shift(), done: false };
      return { value: undefined, done: true };
    },
    [Symbol.asyncIterator]() {
      return this;
    },
  };

  const done = speakChunks(iterator, options);
  return {
    enqueue(text) {
      const value = String(text ?? '').trim();
      if (closed || !value) return;
      pending.push(value);
      wakeReader?.();
      wakeReader = null;
    },
    close() {
      closed = true;
      wakeReader?.();
      wakeReader = null;
    },
    stop() {
      closed = true;
      pending.length = 0;
      wakeReader?.();
      wakeReader = null;
      stop();
    },
    done,
  };
}
