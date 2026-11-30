/**
 * tts-module.js — Text-to-Speech wrapper (swappable interface)
 * Current impl: browser SpeechSynthesis
 * Future: replace internals with Deepgram TTS API
 *
 * Interface:
 *   speak(text: string): void
 *   stop(): void
 *   isSpeaking: boolean
 *   onEnd: () => void   (callback, set by consumer)
 */

export class TTSModule {
  constructor() {
    this.onEnd = null;
    this._utterance = null;
    this._supported = typeof window !== 'undefined' && 'speechSynthesis' in window;
  }

  get isSpeaking() {
    return this._supported && speechSynthesis.speaking;
  }

  stop() {
    if (this._supported) speechSynthesis.cancel();
  }

  speak(text) {
    if (!this._supported || !text?.trim()) return;
    this.stop();

    // Pick a preferred voice: en-US, female preferred for assistant feel
    const voices = speechSynthesis.getVoices();
    const preferred = voices.find(v => v.lang.startsWith('en') && v.name.toLowerCase().includes('female'))
      ?? voices.find(v => v.lang.startsWith('en'))
      ?? voices[0];

    const utt = new SpeechSynthesisUtterance(text);
    if (preferred) utt.voice = preferred;
    utt.rate  = 1.05;
    utt.pitch = 1.0;
    utt.volume = 1.0;

    utt.onend = () => {
      this._utterance = null;
      this.onEnd?.();
    };

    utt.onerror = () => {
      this._utterance = null;
      this.onEnd?.();
    };

    this._utterance = utt;
    speechSynthesis.speak(utt);
  }
}
