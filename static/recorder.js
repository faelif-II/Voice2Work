/**
 * Reusable VoiceToTextRecorder module:
 * - Captures clean mic audio (with echoCancellation + noiseSuppression + autoGainControl)
 *   into a Blob via MediaRecorder so backend Whisper / Gemini can transcribe accurately.
 * - Simultaneously runs Browser Web Speech API as a live preview while speaking.
 */
class VoiceToTextRecorder {
  constructor({
    onTranscriptUpdate,
    onStateChange,
    onAudioReady,
    onError,
    lang = "en-US",
  } = {}) {
    this.onTranscriptUpdate = onTranscriptUpdate || (() => {});
    this.onStateChange = onStateChange || (() => {});
    this.onAudioReady = onAudioReady || (() => {});
    this.onError = onError || ((err) => console.error(err));
    this.lang = lang;

    this.isRecording = false;
    this.finalTranscript = "";
    this.interimTranscript = "";
    this.recognition = null;
    this.mediaRecorder = null;
    this.audioChunks = [];
    this.audioBlob = null;

    this._initSpeechRecognition();
  }

  _initSpeechRecognition() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      // Non-fatal: MediaRecorder still works and backend Whisper will transcribe
      return;
    }

    const recognition = new SpeechRecognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = this.lang;

    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const transcriptSegment = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          this.finalTranscript += transcriptSegment + " ";
        } else {
          interim += transcriptSegment;
        }
      }
      this.interimTranscript = interim;
      this.onTranscriptUpdate({
        finalText: this.finalTranscript.trim(),
        interimText: this.interimTranscript,
        fullText: (this.finalTranscript + this.interimTranscript).trim(),
      });
    };

    recognition.onerror = (event) => {
      // Ignore benign 'no-speech' or 'aborted' during preview
      if (event.error !== "no-speech" && event.error !== "aborted") {
        this.onError(`Live preview note: ${event.error} (backend audio transcription will still run)`);
      }
    };

    recognition.onend = () => {
      if (this.isRecording) {
        try {
          recognition.start();
        } catch (_) {}
      }
    };

    this.recognition = recognition;
  }

  async start() {
    if (this.isRecording) return;

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });

      this.audioChunks = [];
      this.audioBlob = null;

      const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "audio/webm";

      this.mediaRecorder = new MediaRecorder(stream, { mimeType });
      this.mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) this.audioChunks.push(e.data);
      };
      this.mediaRecorder.onstop = () => {
        this.audioBlob = new Blob(this.audioChunks, { type: mimeType });
        stream.getTracks().forEach((track) => track.stop());
        this.onAudioReady(this.audioBlob, this.getText());
      };

      this.finalTranscript = "";
      this.interimTranscript = "";
      this.isRecording = true;

      this.mediaRecorder.start(250); // collect chunks every 250ms
      if (this.recognition) {
        try {
          this.recognition.start();
        } catch (_) {}
      }
      this.onStateChange(true);
    } catch (err) {
      this.onError(`Microphone access denied or unavailable: ${err.message}`);
    }
  }

  stop() {
    if (!this.isRecording) return;
    this.isRecording = false;

    if (this.recognition) {
      try {
        this.recognition.stop();
      } catch (_) {}
    }
    if (this.mediaRecorder && this.mediaRecorder.state !== "inactive") {
      this.mediaRecorder.stop();
    }
    this.onStateChange(false);
  }

  toggle() {
    if (this.isRecording) {
      this.stop();
    } else {
      this.start();
    }
  }

  getText() {
    return (this.finalTranscript + this.interimTranscript).trim();
  }

  async transcribeAudioBlob(blob, { filename = "recording.webm", geminiApiKey = null, modelSize = "base", autoPlan = true, targetDate = null, planFromOverride = null, forceOffline = false } = {}) {
    const formData = new FormData();
    formData.append("audio", blob, filename);
    formData.append("model_size", modelSize);
    formData.append("auto_plan", autoPlan ? "true" : "false");
    formData.append("force_offline", forceOffline ? "true" : "false");
    if (targetDate) {
      formData.append("target_date", targetDate);
    }
    if (planFromOverride) {
      formData.append("plan_from_override", planFromOverride);
    }
    if (!forceOffline && geminiApiKey && geminiApiKey.trim()) {
      formData.append("gemini_api_key", geminiApiKey.trim());
    }

    const res = await fetch("/api/transcribe", {
      method: "POST",
      body: formData,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Audio transcription failed");
    return data;
  }

  async saveTextToBackend(customText) {
    const textToSave = customText !== undefined ? customText : this.getText();
    const res = await fetch("/api/save-transcript", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: textToSave }),
    });
    if (!res.ok) throw new Error("Failed to save transcript to backend");
    return await res.json();
  }

  downloadTextFile(filename = "recorded_text.txt", customText) {
    const textToSave = customText !== undefined ? customText : this.getText();
    const blob = new Blob([textToSave], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  }
}

window.VoiceToTextRecorder = VoiceToTextRecorder;
