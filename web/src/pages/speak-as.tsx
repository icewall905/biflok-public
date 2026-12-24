import { useEffect, useState } from "react";

export type Speaker = { speak_as?: string; speak_as_trust?: "recognized" | "probable" | "verified" };

export function SpeakAs({ disabled, onChange }: { disabled: boolean; onChange: (speaker: Speaker) => void }) {
  const [people, setPeople] = useState<{ key: string; display_name: string; enabled: boolean }[]>([]);
  const [person, setPerson] = useState("");
  const [trust, setTrust] = useState<NonNullable<Speaker["speak_as_trust"]>>("recognized");
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    void fetch("/admin/api/people").then(response => {
      if (!response.ok) throw new Error("Profiles unavailable");
      return response.json();
    }).then(setPeople).catch(() => setUnavailable(true));
  }, []);
  return <div className="people-actions">
    <label>Speak as <select aria-label="Speak as" value={person} disabled={disabled || unavailable} onChange={event => {
      setPerson(event.target.value);
      onChange({ speak_as: event.target.value || undefined, speak_as_trust: trust });
    }}>
      <option value="">{unavailable ? "People unavailable" : "Your sign-in"}</option>
      {people.filter(profile => profile.enabled).map(profile => <option key={profile.key} value={profile.key}>{profile.display_name}</option>)}
    </select></label>
    {person && <label>Trust <select aria-label="Trust" value={trust} disabled={disabled} onChange={event => {
      const next = event.target.value as typeof trust;
      setTrust(next);
      onChange({ speak_as: person, speak_as_trust: next });
    }}>
      <option value="recognized">Recognized</option>
      <option value="verified">Verified</option>
      <option value="probable">Probable</option>
    </select></label>}
  </div>;
}
