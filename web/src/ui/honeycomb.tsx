// HoneycombPattern: the brand lattice, a decorative band for page headers and empty states.
//
// The geometry is inlined from biflok-redesign/brand-kit/patterns/honeycomb.svg: 25 hexagons on a
// 110.85125168440814 x 96 tile, whose points are copied unchanged here so they can be diffed
// against the kit file. Two things from that file are deliberately left out: the opaque Hive
// background plate (it would paint over whatever the band sits in, and the band takes its colour
// from the theme instead) and the "gold"/"wing" gradients, which nothing in the file references.
//
// Decorative only: aria-hidden, no focus target, no pointer events, and it owns its own row of the
// page rather than sitting behind content, so it is never a background for text or logs. Nothing
// here animates, so there is nothing for prefers-reduced-motion to switch off.
//
// style.css gives the band a height on a hexagon boundary (64px header, 96px empty state); a caller
// that overrides the height crops the lattice rather than resizing it, so pass density for that.
//
// "Use only in header and empty states" is a usage rule for the pages that adopt it; this component
// is not wired into any page yet. A header band and an empty-state band above its label:
//
//   <HoneycombPattern />
//   <EmptyState title="No jobs yet">Nothing has run in this household yet.</EmptyState>
//   <HoneycombPattern variant="empty" density="dense" className="jobs-honeycomb" />
import { useId } from "react";

export type HoneycombVariant = "header" | "empty";
export type HoneycombDensity = "sparse" | "dense";

// The kit's tile as the sheet sizes it: two 55.43 x 64 hexagons across, and two rows on a 48px
// (1.5R) pitch.
const TILE_WIDTH = 110.85125168440814;
const TILE_HEIGHT = 96;

// Sparse draws the tile at its authored size; dense shrinks it so more cells fit the same band. The
// stroke is authored in tile units and scales with it, so a 1px line stays a hairline.
const tileScale: Record<HoneycombDensity, number> = { sparse: 1, dense: 0.6 };

const variantClass: Record<HoneycombVariant, string> = {
  header: "honeycomb-header",
  empty: "honeycomb-empty",
};

const densityClass: Record<HoneycombDensity, string> = {
  sparse: "honeycomb-sparse",
  dense: "honeycomb-dense",
};

export function HoneycombPattern({ variant = "header", density = "sparse", className }: {
  variant?: HoneycombVariant;
  density?: HoneycombDensity;
  className?: string;
}) {
  // useId keeps two patterns on one page distinct; its colons (and any future decoration) are not
  // safe inside url(#...), so they are stripped.
  const patternId = `honeycomb-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const classes = ["honeycomb", variantClass[variant], densityClass[density], className]
    .filter(Boolean).join(" ");
  return <div className={classes} aria-hidden="true">
    <svg className="honeycomb-lattice" width="100%" height="100%" focusable="false">
      <defs>
        <pattern id={patternId} width={TILE_WIDTH} height={TILE_HEIGHT} patternUnits="userSpaceOnUse"
          patternTransform={`scale(${tileScale[density]})`}>
          <g fill="none" stroke="currentColor" strokeWidth={1} strokeLinejoin="round">
            <polygon points="-27.71,-80.00 0.00,-64.00 0.00,-32.00 -27.71,-16.00 -55.43,-32.00 -55.43,-64.00" />
            <polygon points="27.71,-80.00 55.43,-64.00 55.43,-32.00 27.71,-16.00 -0.00,-32.00 0.00,-64.00" />
            <polygon points="83.14,-80.00 110.85,-64.00 110.85,-32.00 83.14,-16.00 55.43,-32.00 55.43,-64.00" />
            <polygon points="138.56,-80.00 166.28,-64.00 166.28,-32.00 138.56,-16.00 110.85,-32.00 110.85,-64.00" />
            <polygon points="193.99,-80.00 221.70,-64.00 221.70,-32.00 193.99,-16.00 166.28,-32.00 166.28,-64.00" />
            <polygon points="-55.43,-32.00 -27.71,-16.00 -27.71,16.00 -55.43,32.00 -83.14,16.00 -83.14,-16.00" />
            <polygon points="0.00,-32.00 27.71,-16.00 27.71,16.00 0.00,32.00 -27.71,16.00 -27.71,-16.00" />
            <polygon points="55.43,-32.00 83.14,-16.00 83.14,16.00 55.43,32.00 27.71,16.00 27.71,-16.00" />
            <polygon points="110.85,-32.00 138.56,-16.00 138.56,16.00 110.85,32.00 83.14,16.00 83.14,-16.00" />
            <polygon points="166.28,-32.00 193.99,-16.00 193.99,16.00 166.28,32.00 138.56,16.00 138.56,-16.00" />
            <polygon points="-27.71,16.00 0.00,32.00 0.00,64.00 -27.71,80.00 -55.43,64.00 -55.43,32.00" />
            <polygon points="27.71,16.00 55.43,32.00 55.43,64.00 27.71,80.00 -0.00,64.00 0.00,32.00" />
            <polygon points="83.14,16.00 110.85,32.00 110.85,64.00 83.14,80.00 55.43,64.00 55.43,32.00" />
            <polygon points="138.56,16.00 166.28,32.00 166.28,64.00 138.56,80.00 110.85,64.00 110.85,32.00" />
            <polygon points="193.99,16.00 221.70,32.00 221.70,64.00 193.99,80.00 166.28,64.00 166.28,32.00" />
            <polygon points="-55.43,64.00 -27.71,80.00 -27.71,112.00 -55.43,128.00 -83.14,112.00 -83.14,80.00" />
            <polygon points="0.00,64.00 27.71,80.00 27.71,112.00 0.00,128.00 -27.71,112.00 -27.71,80.00" />
            <polygon points="55.43,64.00 83.14,80.00 83.14,112.00 55.43,128.00 27.71,112.00 27.71,80.00" />
            <polygon points="110.85,64.00 138.56,80.00 138.56,112.00 110.85,128.00 83.14,112.00 83.14,80.00" />
            <polygon points="166.28,64.00 193.99,80.00 193.99,112.00 166.28,128.00 138.56,112.00 138.56,80.00" />
            <polygon points="-27.71,112.00 0.00,128.00 0.00,160.00 -27.71,176.00 -55.43,160.00 -55.43,128.00" />
            <polygon points="27.71,112.00 55.43,128.00 55.43,160.00 27.71,176.00 -0.00,160.00 0.00,128.00" />
            <polygon points="83.14,112.00 110.85,128.00 110.85,160.00 83.14,176.00 55.43,160.00 55.43,128.00" />
            <polygon points="138.56,112.00 166.28,128.00 166.28,160.00 138.56,176.00 110.85,160.00 110.85,128.00" />
            <polygon points="193.99,112.00 221.70,128.00 221.70,160.00 193.99,176.00 166.28,160.00 166.28,128.00" />
          </g>
        </pattern>
      </defs>
      {/* stroke="none": the global svg rule strokes the element, and this rect only carries the tile. */}
      <rect width="100%" height="100%" fill={`url(#${patternId})`} stroke="none" />
    </svg>
  </div>;
}
