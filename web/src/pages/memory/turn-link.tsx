// The turn a memory was learned from, as a link to that turn's page.
import { Link, pathFor } from "../../lib/router";

export function TurnLink({ turn }: { turn?: number | null }) {
  return turn ? <Link to={pathFor("monitor.turn", { turn: String(turn) })}>From turn #{turn}</Link> : null;
}
