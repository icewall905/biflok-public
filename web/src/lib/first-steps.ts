// The order in which a new installation is connected, read off the same checks as the Services card.
type Check = { id: string; state: "up" | "degraded" | "down" | "off"; detail: string | null };

const order = [
  { id: "model.primary", label: "A language model", why: "It writes the answers.", path: "/settings/models", needed: true },
  { id: "home.assistant", label: "Home Assistant", why: "It is the way to lights, speakers and rooms.",
    path: "/settings/home-assistant", needed: true },
  { id: "voice.stt", label: "Speech to text", why: "It turns what a room says into words.",
    path: "/settings/speech", needed: false },
  { id: "voice.tts", label: "Text to speech", why: "It gives the assistant a voice.",
    path: "/settings/speech", needed: false },
  { id: "model.fallback", label: "A second model", why: "It answers when the first one cannot.",
    path: "/settings/models", needed: false },
  { id: "messaging.matrix", label: "Matrix", why: "It carries reminders and alerts to a phone.",
    path: "/settings/matrix", needed: false },
] as const;

export function firstSteps(checks: readonly Check[]) {
  return order.flatMap(step => {
    const check = checks.find(item => item.id === step.id);
    return check ? [{ ...step, state: check.state, detail: check.detail }] : [];
  });
}
