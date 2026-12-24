// Appearance: pick the console's colour theme. Every palette keeps the golden bee identity —
// honey, amber, bronze and beeswax tones with a gold edge on honeycomb shapes.
import { Card } from "../ui";
import { applyTheme, THEMES, type ThemeId } from "../lib/themes";

/** What the settings search matches, beyond the section title. */
export const keywords = ["theme", "appearance", "color", "colour", "dark", "light", "palette",
  "hive noir", "ember", "dusk", "forest", "solar", "meadow", "sunrise",
  "amber", "bronze", "midnight", "honey", "beeswax", "morning", "gold", "golden",
  "purple", "green", "sage", "peach", "white", "black"];

export function AppearanceSettings({ theme, onTheme }: {
  theme: ThemeId;
  onTheme: (id: ThemeId) => void;
}) {
  const dark = THEMES.filter(t => t.mode === "dark");
  const light = THEMES.filter(t => t.mode === "light");

  function pick(id: ThemeId) {
    applyTheme(id);
    onTheme(id);
  }

  return <>
    <Card title="Theme" appliesTo="You"
      description="The console's colour palette. Every theme keeps the bee identity: golden honey, warm amber and a gold edge on honeycomb shapes.">
      <div className="theme-grid" role="group" aria-label="Dark themes">
        <p className="theme-group-label">Dark</p>
        {dark.map(t => <ThemeCard key={t.id} def={t} active={theme === t.id} onPick={pick} />)}
        <p className="theme-group-label">Light</p>
        {light.map(t => <ThemeCard key={t.id} def={t} active={theme === t.id} onPick={pick} />)}
      </div>
    </Card>
    <Card title="About these themes" appliesTo="You">
      <p className="helper">
        The eight palettes range widely: neutral black, warm comb, aubergine dusk and deep forest
        for dark; pure white, cream, sage meadow and peach sunrise for light. All share honey-gold
        as the signal colour and a thin gold edge on hexagons and live cells. Status colours keep
        their meaning in every theme — green is ok, red is failed, orange needs you, teal is info.
      </p>
      <p className="helper">
        Your choice is saved in this browser and applies to this device only. The sidebar button
        still toggles between the last dark and light theme you used.
      </p>
    </Card>
  </>;
}

function ThemeCard({ def, active, onPick }: {
  def: (typeof THEMES)[number];
  active: boolean;
  onPick: (id: ThemeId) => void;
}) {
  const p = def.preview;
  return <button
    type="button"
    className="theme-card"
    aria-pressed={active}
    onClick={() => onPick(def.id)}
  >
    <span className="theme-preview" aria-hidden="true"
      style={{ background: p.bg, borderColor: p.surface }}>
      <span className="theme-preview-bg" style={{ background: p.bg }}>
        <span className="theme-preview-accent" style={{ background: p.accent }} />
        <span className="theme-preview-surface" style={{ background: p.surface }} />
        <span className="theme-preview-surface" style={{ background: p.accent, opacity: 0.4 }} />
      </span>
      <span className="theme-preview-swatch" style={{ background: p.surface, color: p.text }}>
        Aa
      </span>
      <span className="theme-preview-swatch" style={{ background: p.accent, color: p.bg }}>
        Aa
      </span>
    </span>
    <span className="theme-card-name">
      {def.name}
      {active && <span className="theme-card-badge"> · Active</span>}
    </span>
    <span className="theme-card-desc">{def.description}</span>
  </button>;
}
