import { date } from "../lib/format";
import type { Job, JobKind, NotifyStatus, StoredJobKind } from "../lib/types";

export const jobKinds: Record<JobKind, string> = { timer: "Timer", reminder: "Reminder", intention: "Intention" };
export const jobKindLabel = (kind: StoredJobKind): string => kind === "mail_alert" ? "Mail alert" : jobKinds[kind];

export const jobStates: Record<Job["status"], string> = {
  queued: "Scheduled", leased: "Due", delivered: "In inbox", cancelled: "Canceled",
};

export const notifyLabels: Record<NotifyStatus, string> = {
  pending: "Pending", sent: "Sent", failed: "Failed", uncertain: "Uncertain", skipped: "No target",
};

export const emptyJob = { kind: "timer" as JobKind, message: "", due_at: "" };

export const jobPageSize = 25;

export function notifyTitle(job: Job) {
  switch (job.notify_status) {
    case "failed":
    case "uncertain":
      return job.notify_error ?? "Home Assistant did not accept the reminder.";
    case "skipped":
      return "No notify service is configured for this reminder's owner.";
    case "pending":
      return "Waiting to be delivered to Home Assistant.";
    case "sent":
      return job.notified_at ? `Notified ${date.format(new Date(job.notified_at))}` : "Delivered to Home Assistant.";
    default:
      return undefined;
  }
}

export function Notified({ job }: { job: Job }) {
  const status = job.notify_status;
  const failed = status === "failed" || status === "uncertain";
  return <span className={`job-notify ${status ?? "none"}`} title={notifyTitle(job)}>
    <span className="notify-pill">{status ? notifyLabels[status] : "—"}</span>
    {failed && job.notified_at && <span className="notify-time">{date.format(new Date(job.notified_at))}</span>}
  </span>;
}

export function localDateTime(value: string) {
  const parsed = new Date(value);
  return new Date(parsed.getTime() - parsed.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
