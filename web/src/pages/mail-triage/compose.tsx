// Mail › Mailbox › compose (04 §4.3, MC-19): ONE form for reply, reply all, forward and new mail.
// A reply can ask Postmaster to write a draft ("Generate reply"): the text lands in the editor for
// the person to read and change, and a Postmaster-written text is only sent after a confirmation
// that shows exactly who gets it. Nothing is ever sent without the person pressing Send.
// The Mailbox replaces the reader with this pane while composing.
// Data: GET /mail/accounts/{id}/messages/{uid}/reply-preview?folder&all= (a reply's recipients, which
// the server chooses — D4, never this form); GET /mail/preferences (the signature to prefill);
// POST /mail/accounts/{id}/messages/{uid}/draft-reply {folder, instruction, reply_all} (Postmaster's
// draft; sends nothing); POST /mail/accounts/{id}/send {kind, folder, uid, to, cc, bcc, subject, text}
// — a reply sends no to/cc/bcc (D4). Errors show the 03 §3.7 words (sendErrorMessage).
// Mail is untrusted: the quoted original and every header render as React text, never as markup.
import { useCallback, useEffect, useRef, useState } from "react";

import { createPortal } from "react-dom";

import type { Request } from "../../lib/api";
import {
  composeBody, composeTitle, draftBody, draftReplyPath, errorCode, isReplyKind, PREFERENCES_PATH,
  replyPreviewPath, sendErrorMessage, sendPath, sentLine, signatureSuffix, ASK_MAX_INSTRUCTION,
} from "../../lib/mail-triage-view";
import type { MailPreferences, MailReplyPreview, MailSent } from "../../lib/mail-triage-types";
import type { ComposeKind } from "../../lib/mail-triage-view";
import { Button, HexLoader, StatusMessage } from "../../ui";
import { IconClose, IconRefresh, IconSparkle } from "./mail-icons";

/** What the pane composes: one message of a folder, or a new mail (folder and uid null). */
export type ComposeTarget = {
  kind: ComposeKind;
  accountId: number;
  folder: string | null;
  uid: number | null;
  /** True for "Generate reply": Postmaster drafts the text as soon as the reply is ready. */
  generate?: boolean;
};

export type ComposeFormProps = {
  request: Request;
  target: ComposeTarget;
  /** Cancel/back: the Mailbox returns to the reader. */
  onClose: () => void;
  /** Told once a mail was sent, so the Mailbox can say so. */
  onSent?: (sent: MailSent) => void;
};

/** Postmaster's draft of a reply (POST draft-reply): the text only, nothing sent. */
type DraftReply = { text: string; model_name?: string | null; latency_ms?: number | null };

/** The send/ask POST: `busy` while one is underway, the 201 row once it lands. */
function useSend(request: Request) {
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<MailSent | null>(null);
  async function post<K extends string>(path: string, body: object, errorKey: K): Promise<{ sent: MailSent } | Record<K, string>> {
    setBusy(true);
    try {
      const value = await request<MailSent>(path, body, "POST");
      setSent(value);
      return { sent: value };
    } catch (error) {
      return { [errorKey]: sendErrorMessage(error) } as Record<K, string>;
    } finally {
      setBusy(false);
    }
  }
  return { busy, sent, post };
}

/**
 * The draft after the preferences signature arrives: only an untouched field takes it, so a
 * signature the person already edited is never re-appended and a late one never overwrites typing.
 */
export function applySignatureToDraft(
  draft: { text: string; edited: boolean }, suffix: string,
): { text: string; edited: boolean } {
  return draft.edited ? draft : { text: draft.text + suffix, edited: false };
}

/** The pane's top bar: a title and a close button that returns to the reader. */
function ComposeHead({ title, kicker, onClose }: { title: string; kicker: string; onClose: () => void }) {
  return <header className="mail-compose-head">
    <div className="mail-compose-title">
      <span className="mail-compose-kicker">{kicker}</span>
      <h2>{title}</h2>
    </div>
    <Button className="mail-compose-close" onClick={onClose} aria-label="Close compose"><IconClose /></Button>
  </header>;
}


/** The last look before a Postmaster-written mail goes out: who gets it, the subject and the text. */
function ConfirmSendDialog({ to, cc, subject, text, busy, onCancel, onConfirm }: {
  to: string; cc: string; subject: string; text: string; busy: boolean;
  onCancel: () => void; onConfirm: () => void;
}) {
  const sendRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { sendRef.current?.focus(); }, []);
  return createPortal(<div className="mail-confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !busy) onCancel(); }}>
    <div className="mail-confirm" role="alertdialog" aria-modal="true" aria-labelledby="mail-confirm-title"
      aria-describedby="mail-confirm-text"
      onKeyDown={event => { if (event.key === "Escape" && !busy) { event.stopPropagation(); onCancel(); } }}>
      <h2 id="mail-confirm-title"><span className="mail-ask-icon" aria-hidden="true"><IconSparkle /></span>Send this reply?</h2>
      <p className="helper">Postmaster wrote this text. Check it before it goes out.</p>
      <dl className="mail-headers mail-recipients">
        <div><dt>To</dt><dd>{to || "—"}</dd></div>
        {cc ? <div><dt>Cc</dt><dd>{cc}</dd></div> : null}
        <div><dt>Subject</dt><dd>{subject || "(no subject)"}</dd></div>
      </dl>
      <pre id="mail-confirm-text" className="mail-text mail-confirm-text">{text}</pre>
      <div className="button-line mail-confirm-actions">
        <Button disabled={busy} onClick={onCancel}>Keep editing</Button>
        <button type="button" className="action" ref={sendRef} disabled={busy} aria-busy={busy || undefined}
          onClick={onConfirm}>Send now</button>
      </div>
    </div>
  </div>, document.body);
}

/**
 * The compose pane: reply/reply_all load the reply preview first and show its To/Cc read-only; the
 * text starts with the signature when saved (only while untouched); a reply can ask Postmaster for a
 * draft, which only goes out after the confirmation; a sent mail shows "Sent to …".
 */
export function ComposeForm({ request, target, onClose, onSent }: ComposeFormProps) {
  const { kind, accountId, folder, uid } = target;
  const reply = isReplyKind(kind);
  const [preview, setPreview] = useState<MailReplyPreview | null>(null);
  const [previewPhase, setPreviewPhase] = useState<"loading" | "ready" | "blocked" | "error">(reply ? "loading" : "ready");
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [subject, setSubject] = useState("");
  const [to, setTo] = useState("");
  const [cc, setCc] = useState("");
  const [bcc, setBcc] = useState("");
  const [showCc, setShowCc] = useState(false);
  const [text, setText] = useState("");
  // The draft and whether the person has typed in it: once edited, the field is theirs and a
  // late signature is not appended (and a prefilled signature is never re-appended on edit).
  const draft = useRef<{ text: string; edited: boolean }>({ text: "", edited: false });
  const [formError, setFormError] = useState<string | null>(null);
  const [showQuote, setShowQuote] = useState(false);
  // Postmaster's help: the person's optional guidance, whether a draft is being written, and
  // whether the text in the editor came from Postmaster (then Send asks first).
  const [guidance, setGuidance] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [generated, setGenerated] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const autoGenerated = useRef(false);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const { busy, sent, post } = useSend(request);

  function changeText(value: string) {
    draft.current = { text: value, edited: true };
    setText(value);
  }

  // A reply's recipients, subject and quote come from the server (D4); a 422 no_reply_address
  // blocks sending with the 03 §3.7 words. A stale preview never reaches the form.
  useEffect(() => {
    if (!reply || folder == null || uid == null) return;
    let active = true;
    setPreviewPhase("loading");
    setPreviewError(null);
    setSubject("");
    setText("");
    draft.current = { text: "", edited: false };
    void request<MailReplyPreview>(replyPreviewPath(accountId, uid, folder, kind === "reply_all")).then(value => {
      if (!active) return;
      setPreview(value);
      setSubject(value.subject ?? "");
      setPreviewPhase("ready");
    }).catch(error => {
      if (!active) return;
      setPreview(null);
      setPreviewError(sendErrorMessage(error));
      setPreviewPhase(errorCode(error) === "no_reply_address" ? "blocked" : "error");
    });
    return () => { active = false; };
  }, [request, reply, accountId, uid, folder, kind]);

  // The signature: appended after what is typed. A failure leaves the form composable; a form that
  // already opened for another target is untouched (the effect above cleared it).
  useEffect(() => {
    let active = true;
    void request<MailPreferences>(PREFERENCES_PATH).then(value => {
      if (!active) return;
      const next = applySignatureToDraft(draft.current, signatureSuffix(value?.signature));
      draft.current = next;
      setText(next.text);
    }).catch(() => { /* composing does not wait for the signature */ });
    return () => { active = false; };
  }, [request, accountId, kind, folder, uid]);

  // Postmaster writes a draft into the editor; nothing is sent. The draft carries the signature.
  const generate = useCallback(async (words: string) => {
    if (!reply || folder == null || uid == null) return;
    const checked = draftBody(folder, words, kind === "reply_all");
    if ("error" in checked) { setDraftError(checked.error); return; }
    setDrafting(true);
    setDraftError(null);
    try {
      const value = await request<DraftReply>(draftReplyPath(accountId, uid), checked.body, "POST");
      draft.current = { text: value.text, edited: true };
      setText(value.text);
      setGenerated(true);
      requestAnimationFrame(() => textRef.current?.focus());
    } catch (error) {
      setDraftError(sendErrorMessage(error));
    } finally {
      setDrafting(false);
    }
  }, [request, reply, folder, uid, kind, accountId]);

  // "Generate reply" from the reader: write the first draft once the reply can be sent at all.
  useEffect(() => {
    if (!target.generate || autoGenerated.current || previewPhase !== "ready") return;
    autoGenerated.current = true;
    void generate("");
  }, [target.generate, previewPhase, generate]);

  // Focus the first field the person needs once the form is ready.
  useEffect(() => {
    if (previewPhase !== "ready" || target.generate) return;
    requestAnimationFrame(() => {
      if (reply) {
        textRef.current?.focus();
        textRef.current?.setSelectionRange(0, 0);
      }
    });
  }, [previewPhase, reply, target.generate]);

  function checkedBody() {
    setFormError(null);
    const checked = composeBody({
      kind, folder: folder ?? undefined, uid: uid ?? undefined, to, cc, bcc, subject, text,
    });
    if ("errors" in checked) { setFormError(checked.errors.join(" ")); return null; }
    if (!text.trim()) { setFormError("Write something before sending."); return null; }
    return checked.body;
  }

  async function deliver() {
    const body = checkedBody();
    if (!body) { setConfirming(false); return; }
    const answer = await post(sendPath(accountId), body, "error");
    setConfirming(false);
    if ("error" in answer) setFormError(answer.error);
    else onSent?.(answer.sent);
  }

  function send() {
    if (busy || drafting) return;
    if (!checkedBody()) return;
    // A Postmaster-written text is never sent on one click: the person confirms it first.
    if (generated) { setConfirming(true); return; }
    void deliver();
  }

  const title = reply && kind === "reply_all" ? "Reply all" : composeTitle(kind);
  const blocked = reply && previewPhase !== "ready";
  const sentNow = sent && sent.status !== "failed" ? sent : null;
  const toLine = reply ? (preview?.to ?? []).join(", ") : to;
  const ccLine = reply ? (preview?.cc ?? []).join(", ") : cc;

  if (sentNow) {
    return <article className="mail-compose mail-compose-sent">
      <ComposeHead title={title} kicker="Sent" onClose={onClose} />
      <div className="mail-compose-body">
        <div className="mail-sent-check" aria-hidden="true">✓</div>
        <StatusMessage tone="ok">Sent to {sentLine(sentNow)}</StatusMessage>
        {!sentNow.saved_to_sent && <StatusMessage tone="warn">Not saved to Sent</StatusMessage>}
        <p className="helper">Subject: {sentNow.subject || "(no subject)"}</p>
        {sentNow.text ? <pre className="mail-text" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}>{sentNow.text}</pre> : null}
        <div className="button-line">
          <Button variant="primary" onClick={onClose}>Back to the message</Button>
        </div>
      </div>
    </article>;
  }

  return <article className={`mail-compose${generated || drafting ? " is-generated" : ""}`}
    onKeyDown={event => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) { event.preventDefault(); send(); }
      if (event.key === "Escape" && !confirming && !busy) { event.preventDefault(); onClose(); }
    }}>
    <ComposeHead title={title} kicker={generated ? "Draft by Postmaster" : "Compose"} onClose={onClose} />
    <div className="mail-compose-body">
      {reply && previewPhase === "loading" && <div className="mail-state"><HexLoader label="Loading the reply" /></div>}
      {previewPhase === "blocked" && <StatusMessage tone="error">{previewError}</StatusMessage>}
      {previewPhase === "error" && <StatusMessage tone="error">Could not prepare the reply: {previewError}</StatusMessage>}

      {!blocked && <>
        {reply
        ? <dl className="mail-headers mail-recipients">
            <div><dt>To</dt><dd>{preview?.to.length ? preview.to.join(", ") : "—"}</dd></div>
            {preview?.cc.length ? <div><dt>Cc</dt><dd>{preview.cc.join(", ")}</dd></div> : null}
            <div><dt>Subject</dt><dd>{subject || "(no subject)"}</dd></div>
          </dl>
        : <div className="mail-compose-fields">
          <div className="mail-compose-line">
            <label htmlFor="mail-to">To</label>
            <input id="mail-to" value={to} maxLength={2000} autoFocus placeholder="name@example.com, …"
              onChange={event => setTo(event.target.value)} />
            {!showCc && <Button variant="link" className="mail-cc-toggle" onClick={() => setShowCc(true)}>Cc / Bcc</Button>}
          </div>
          {showCc && <>
            <div className="mail-compose-line">
              <label htmlFor="mail-cc">Cc</label>
              <input id="mail-cc" value={cc} maxLength={2000} onChange={event => setCc(event.target.value)} />
            </div>
            <div className="mail-compose-line">
              <label htmlFor="mail-bcc">Bcc</label>
              <input id="mail-bcc" value={bcc} maxLength={2000} onChange={event => setBcc(event.target.value)} />
            </div>
          </>}
          <div className="mail-compose-line">
            <label htmlFor="mail-subject">Subject</label>
            <input id="mail-subject" value={subject} maxLength={300} onChange={event => setSubject(event.target.value)} />
          </div>
        </div>}

        {reply && <section className={`mail-assist${drafting ? " is-busy" : ""}`} aria-label="Postmaster">
          <span className="mail-ask-icon" aria-hidden="true"><IconSparkle /></span>
          <input className="mail-assist-input" value={guidance} maxLength={ASK_MAX_INSTRUCTION}
            placeholder={generated ? "Tell Postmaster what to change…" : "Optional: what should the reply say?"}
            aria-label="Guidance for Postmaster"
            onChange={event => setGuidance(event.target.value)}
            onKeyDown={event => { if (event.key === "Enter" && !event.metaKey && !event.ctrlKey) { event.preventDefault(); void generate(guidance); } }} />
          <Button className="mail-tool-btn" busy={drafting} onClick={() => void generate(guidance)}>
            {generated ? <><IconRefresh /><span>Regenerate</span></> : <><IconSparkle /><span>Generate reply</span></>}
          </Button>
        </section>}
        {draftError && <StatusMessage tone="error">{draftError}</StatusMessage>}

        <div className={`mail-editor${drafting ? " is-drafting" : ""}`}>
          <textarea ref={textRef} value={text} rows={12} maxLength={20000} aria-label={kind === "new" ? "Text" : "Your reply"}
            placeholder={drafting ? "Postmaster is writing…" : "Write your message"}
            readOnly={drafting} aria-busy={drafting || undefined}
            onChange={event => changeText(event.target.value)} />
          {drafting && <div className="mail-editor-shimmer" aria-hidden="true" />}
        </div>
        {generated && !drafting && <p className="helper mail-generated-note">
          Written by Postmaster. Read it and edit anything; you will confirm before it is sent.
        </p>}

        {reply && preview?.quoted
          ? <div className="mail-quote">
            <Button variant="link" className="mail-quote-toggle" aria-expanded={showQuote}
              onClick={() => setShowQuote(value => !value)}>
              {showQuote ? "Hide quoted original" : "Show quoted original"}
            </Button>
            {showQuote && <pre className="mail-text" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}>{preview.quoted}</pre>}
          </div>
          : null}

        {formError && <StatusMessage tone="error">{formError}</StatusMessage>}
        <div className="button-line mail-compose-actions">
          <Button variant="primary" busy={busy} disabled={blocked || drafting} onClick={send}>
            {generated ? "Review and send" : "Send"}
          </Button>
          <Button disabled={busy} onClick={onClose}>Discard</Button>
          <span className="helper mail-kbd-hint"><kbd>Ctrl</kbd>+<kbd>Enter</kbd> to send</span>
        </div>
      </>}
      {blocked && <div className="button-line">
        <Button onClick={onClose}>Back to the message</Button>
      </div>}
    </div>
    {confirming && <ConfirmSendDialog to={toLine} cc={ccLine} subject={subject} text={text} busy={busy}
      onCancel={() => setConfirming(false)} onConfirm={() => void deliver()} />}
  </article>;
}
