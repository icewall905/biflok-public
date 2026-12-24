import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { api } from "../lib/api";
import { Button, Page, TextField } from "../ui";

type Clip = { slug: string; updated_at: string | null };
const library = "/media/animal-sounds";
const label = (slug: string) => slug.replaceAll("-", " ").replace(/^./, initial => initial.toUpperCase());
const message = (error: unknown) => error instanceof Error ? error.message : "The request failed.";

export function AnimalSoundsPage({ admin }: { admin: boolean }) {
  const [clips, setClips] = useState<Clip[]>();
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ slug: string; text: string; error?: boolean }>();
  const [problem, setProblem] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const selected = useRef<string>("");
  const playing = useRef<HTMLAudioElement>(null);
  const visible = clips?.filter(clip => label(clip.slug).toLowerCase().includes(search.trim().toLowerCase()));

  useEffect(() => {
    let active = true;
    void api<Clip[]>(library).then(rows => {
      if (active) setClips(rows);
    }).catch(error => {
      if (active) setProblem(message(error));
    });
    return () => { active = false; };
  }, []);

  async function change(slug: string, action: () => Promise<Clip>, verb: string) {
    setBusy(true);
    setProblem("");
    setFeedback(undefined);
    try {
      const updated = await action();
      setClips(rows => rows?.map(row => row.slug === slug ? updated : row));
      setFeedback({ slug, text: `${label(slug)} ${verb}.` });
    } catch (error) {
      setFeedback({ slug, text: message(error), error: true });
    } finally {
      setBusy(false);
    }
  }

  function upload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    const slug = selected.current;
    event.target.value = "";
    if (!file || !slug) return;
    void change(slug, async () => {
      if (file.size > 5 * 1024 * 1024) throw new Error("MP3 files must be 5 MB or smaller.");
      const response = await fetch(`/admin/api${library}/${slug}`, {
        method: "PUT",
        headers: { "Content-Type": "audio/mpeg" },
        body: file,
      });
      const data = await response.json().catch(() => null);
      if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Upload failed.");
      return data;
    }, "replaced");
  }

  return <Page title="Animal sounds" blurb={admin
    ? "Listen to the soundboard and replace any clip with an MP3 up to 5 MB."
    : "Listen to the sounds Biflok plays."}>
    <TextField label="Search sounds" value={search} onChange={setSearch} />
    {admin && <input ref={fileInput} hidden type="file" accept=".mp3,audio/mpeg" onChange={upload} />}
    {problem && <p className="error" role="alert">{problem}</p>}
    {!clips && !problem && <p role="status">Loading sounds…</p>}
    {visible?.length === 0 && <p>No matching sounds.</p>}
    {!!visible?.length && <ul className="animal-sounds">
      {visible.map(({ slug, updated_at }) => <li key={slug}>
        <div><strong>{label(slug)}</strong>{updated_at && <small>Custom clip</small>}</div>
        <audio key={updated_at ?? "original"} controls preload="none" aria-label={`Preview ${label(slug)}`}
          src={`/assets/animal-sounds/${slug}.mp3?v=${encodeURIComponent(updated_at ?? "original")}`}
          onPlay={event => {
            if (playing.current !== event.currentTarget) playing.current?.pause();
            playing.current = event.currentTarget;
          }} />
        {admin && <div className="animal-sound-actions">
          <Button disabled={busy} aria-label={`Replace ${label(slug)}`} onClick={() => {
            selected.current = slug;
            fileInput.current?.click();
          }}>Replace</Button>
          {updated_at && <Button disabled={busy} aria-label={`Restore original ${label(slug)}`}
            onClick={() => void change(slug, () => api<Clip>(`${library}/${slug}`, undefined, "DELETE"), "restored")}>
            Restore original
          </Button>}
        </div>}
        {feedback?.slug === slug && <p className="animal-sound-feedback" role={feedback.error ? "alert" : "status"}>
          {feedback.text}
        </p>}
      </li>)}
    </ul>}
  </Page>;
}
