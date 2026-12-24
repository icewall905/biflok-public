// Brand mark and the animated "thinking" dots.

export function BrandMark() {
  return <img className="brand-mark" src={new URL("../assets/biflok-mark-simple.svg?no-inline", import.meta.url).href}
    width={28} height={28} alt="" />;
}

export function Mark() {
  return <span className="mark" aria-hidden="true"><i /><i /><i /><i /><i /></span>;
}
