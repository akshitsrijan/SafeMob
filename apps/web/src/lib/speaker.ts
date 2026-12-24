// Browsers allow sound only after a tap, so create() must run inside a click handler.
export interface Speaker { say(text: string): void; close(): void }

export function createSpeaker(): Speaker | null {
  let audio: AudioContext;
  try { audio = new AudioContext(); } catch { return null; }
  return {
    say(text) {
      void audio.resume();
      const tone = audio.createOscillator(), volume = audio.createGain();
      volume.gain.value = 0.2;
      tone.frequency.value = 880;
      tone.connect(volume).connect(audio.destination);
      tone.start();
      tone.stop(audio.currentTime + 0.18);
      if ("speechSynthesis" in window) {
        speechSynthesis.cancel();                 // the newest warning matters most
        speechSynthesis.speak(new SpeechSynthesisUtterance(text));
      }
    },
    close() {
      if ("speechSynthesis" in window) speechSynthesis.cancel();
      void audio.close();
    },
  };
}
