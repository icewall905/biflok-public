// Mascot: a role mascot (or the generic bee) with a mood face (UP-61).
//
// The role art stays in its SVG file and loads as an <img>. Every mascot shares the same head and
// visor geometry (the `visor` group in each file), so a mood is drawn as a small overlay SVG that
// repaints the visor with other eyes, rather than shipping four files per role. Happy is the art as
// shipped, so it needs no overlay.
//
// The face is decoration: callers always pair it with a text state label (see HexCell).
import { avatarFor, avatarUrl } from "./avatar-library";
import { accentColor, EYES, type Mood } from "./mood";

// Same pattern as shell/brand.tsx: Vite resolves each URL at build time and emits the file.
const ROLE_ART: Record<string, string> = {
  archivist: new URL("../assets/mascots/archivist.svg", import.meta.url).href,
  coordinator: new URL("../assets/mascots/coordinator.svg", import.meta.url).href,
  planner: new URL("../assets/mascots/planner.svg", import.meta.url).href,
  scout: new URL("../assets/mascots/scout.svg", import.meta.url).href,
  sentinel: new URL("../assets/mascots/sentinel.svg", import.meta.url).href,
  speaker: new URL("../assets/mascots/speaker.svg", import.meta.url).href,
  verifier: new URL("../assets/mascots/verifier.svg", import.meta.url).href,
  worker: new URL("../assets/mascots/worker.svg", import.meta.url).href,
};

/** The art for a brand role, or null for a custom bee (which gets the generic bee). */
export function roleMascot(role: string | null | undefined): string | null {
  return ROLE_ART[(role ?? "").trim().toLowerCase()] ?? null;
}

const HEAD = "translate(75 73) scale(1.15)";

function Visor({ mood }: { mood: Mood }) {
  return <g id="visor">
    <rect width="54" height="34" x="-27" y="-22" fill="#0d0a05" stroke="#0d0a05" strokeWidth="2" rx="15" />
    <path fill="none" stroke="#fff1d2" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" d={EYES[mood]} />
  </g>;
}

/** The simplified bee for user-made bees: same silhouette, body tinted with the bee's accent. */
function GenericBee({ mood, accent }: { mood: Mood; accent?: string | null }) {
  const fill = accentColor(accent);
  return <svg className="mascot-art" viewBox="0 0 160 160" focusable="false" aria-hidden="true">
    <g transform={HEAD} strokeLinecap="round" strokeLinejoin="round">
      <ellipse cx="-31" cy="3" rx="25" ry="13" fill="#fffaf0" opacity=".85" transform="rotate(28 -31 3)" />
      <ellipse cx="31" cy="3" rx="25" ry="13" fill="#fffaf0" opacity=".85" transform="rotate(-28 31 3)" />
      <ellipse cy="27" rx="22" ry="29" fill={fill} />
      <path stroke="#0d0a05" strokeWidth="8" d="M-20 23h40m-36 15h32" />
      <path stroke={fill} strokeWidth="4" d="m-12-27-7-14m31 14 7-14" />
      <circle cx="-19" cy="-42" r="5" fill={fill} />
      <circle cx="19" cy="-42" r="5" fill={fill} />
      <rect width="68" height="48" x="-34" y="-29" rx="22" fill={fill} />
      <Visor mood={mood} />
    </g>
  </svg>;
}

/** A bee's portrait from the avatar library, in a gold-edged hexagon (W2-65). */
export function BeePortrait({ bee, size = 64, alt, className }: {
  bee: { id: string; avatar?: string | null };
  size?: number;
  alt?: string;
  className?: string;
}) {
  return <span className={["bee-portrait", className].filter(Boolean).join(" ")} style={{ width: size, height: size * 1.1547 }}>
    <img src={avatarUrl(avatarFor(bee))} alt={alt ?? ""} width={size} height={size} loading="lazy" decoding="async" />
  </span>;
}

export function Mascot({ role, src, mood = "happy", accent, alt, size = 64, className, bee }: {
  /** Brand role name; picks the art unless `src` is given. Unknown roles get the generic bee. */
  role?: string | null;
  src?: string | null;
  mood?: Mood;
  /** Accent for the generic bee (one of `ACCENTS`). Role art keeps its own colours. */
  accent?: string | null;
  /** Empty by default: the mascot sits next to its visible name and state. */
  alt?: string;
  size?: number;
  className?: string;
  /** When given, the bee's portrait is shown instead of the role mascot. */
  bee?: { id: string; avatar?: string | null } | null;
}) {
  if (bee) return <BeePortrait bee={bee} size={size} alt={alt} className={className} />;
  const art = src ?? roleMascot(role);
  const classes = ["mascot", `mascot-${mood}`, className].filter(Boolean).join(" ");
  return <span className={classes} style={{ width: size, height: size }} data-mood={mood}>
    {art
      ? <>
        <img className="mascot-art" src={art} alt={alt ?? ""} width={size} height={size} />
        {mood !== "happy" && <svg className="mascot-face" viewBox="0 0 160 160" focusable="false" aria-hidden="true">
          <g transform={HEAD}><Visor mood={mood} /></g>
        </svg>}
      </>
      : <GenericBee mood={mood} accent={accent} />}
  </span>;
}
