// The welcome strip: who you are talking to, what today looks like, and the three ways in.
import { Link } from "../../lib/router";
import { longDay, parsed, type MeOverview, type WeatherBrief } from "./shared";
import { temperature } from "../../lib/locale";

const sun = "M10 6.6a3.4 3.4 0 1 0 0 6.8 3.4 3.4 0 0 0 0-6.8zM10 2.6v1.7M10 15.7v1.7M2.6 10h1.7M15.7 10h1.7M4.9 4.9l1.2 1.2M13.9 13.9l1.2 1.2M4.9 15.1l1.2-1.2M13.9 6.1l1.2-1.2";
const cloud = "M6.7 15.3h6.9a3.1 3.1 0 0 0 .3-6.2 4.2 4.2 0 0 0-7.9-1 2.7 2.7 0 0 0 .7 7.2z";
const partly = `${sun}M6.9 15.4h7a3 3 0 0 0 .2-6 4 4 0 0 0-7.6-1 2.6 2.6 0 0 0 .4 7z`;
const rain = "M6.7 13.3h6.9a3.1 3.1 0 0 0 .3-6.2 4.2 4.2 0 0 0-7.9-1 2.7 2.7 0 0 0 .7 7.2zM7.4 15.3l-.8 1.8M10.6 15.3l-.8 1.8M13.8 15.3l-.8 1.8";
const snow = "M6.7 13h6.9a3.1 3.1 0 0 0 .3-6.2 4.2 4.2 0 0 0-7.9-1 2.7 2.7 0 0 0 .7 7.2zM7.6 15.6h.01M10.4 16.6h.01M13.4 15.6h.01";
const storm = "M6.7 12.9h6.9a3.1 3.1 0 0 0 .3-6.2 4.2 4.2 0 0 0-7.9-1 2.7 2.7 0 0 0 .7 7.2zM10.4 14.2 8.6 16.6h2.4l-1.2 1.8";
const fog = "M4 8.4h9.4a2.6 2.6 0 0 0-1-5 3.6 3.6 0 0 0-6.7.6A2.4 2.4 0 0 0 4 8.4zM4.6 11.6h10.8M6 14.6h9";

/** A glyph for whatever word or icon code the weather service uses, without emoji in the page. */
function weatherShape(icon: string): string {
  const word = icon.toLowerCase();
  if (/^11|storm|thunder|light|bolt/.test(word)) return storm;
  if (/^13|snow|sleet|ice|flake/.test(word)) return snow;
  if (/^(09|10)|rain|drizzle|shower|wet/.test(word)) return rain;
  if (/^50|fog|mist|haze|smoke/.test(word)) return fog;
  if (/^(02|03)|part|few|half/.test(word)) return partly;
  if (/^04|cloud|overcast/.test(word)) return cloud;
  if (/^01|clear|sun/.test(word)) return sun;
  return cloud;
}


function WeatherLine({ weather }: { weather: WeatherBrief | null }) {
  if (!weather) return <span className="home-unreadable">Couldn't read this right now.</span>;
  return <span className="home-hero-weather">
    <svg className="home-weather-glyph" viewBox="0 0 20 20" aria-hidden="true">
      <path d={weatherShape(weather.icon)} />
    </svg>
    {weather.summary}, {temperature(weather.temp_c)}
  </span>;
}

/** A mood is either a word or two ("curious") or a sentence the assistant wrote about itself. */
function moodLine(name: string, mood: string | null) {
  const said = mood?.trim();
  if (!said) return `${name} is ready when you are.`;
  if (said.split(/\s+/).length <= 3 && !/[.!?]$/.test(said)) {
    return `${name} is in a ${/\bmood$/i.test(said) ? said : `${said} mood`}.`;
  }
  return `${name} today: ${/[.!?]$/.test(said) ? said : `${said}.`}`;
}

export function Hero({ data, loading, failed }: {
  data: MeOverview | undefined;
  loading: boolean;
  failed: boolean;
}) {
  const greeting = data?.greeting;
  const at = parsed(greeting?.now) ?? new Date();
  const part = greeting?.part_of_day;
  const name = greeting?.name;
  const hello = name && part ? `Good ${part}, ${name}.` : name ? `Hello, ${name}.` : "Welcome back.";
  const assistant = data?.assistant;
  const waiting = loading && !data;

  return <header className="home-hero">
    <div className="home-hero-glow" aria-hidden="true" />
    <div className="home-hero-body">
      <p className="home-hero-date">
        {longDay.format(at)}
        <span className="home-hero-sep" aria-hidden="true">·</span>
        {waiting ? <span className="home-hero-loading" aria-hidden="true" />
          : <WeatherLine weather={data?.weather ?? null} />}
      </p>
      <h1>{hello}</h1>
      {waiting
        ? <p className="home-hero-mood"><span className="home-hero-loading" aria-hidden="true" /></p>
        : failed && !data
          ? <p className="home-unreadable">Couldn't read this right now.</p>
          : assistant
            ? <p className="home-hero-mood">{moodLine(assistant.name, assistant.self_mood)}</p>
            : <p className="home-unreadable">Couldn't read this right now.</p>}
      {data?.fun_fact && <p className="home-hero-fact">{data.fun_fact}</p>}
      <div className="button-line home-hero-actions">
        <Link className="action" to="/chat?voice=1"
          title="Hands-free: speak, and the assistant answers out loud.">Talk</Link>
        <Link className="secondary" to="/chat">Chat</Link>
        <Link className="secondary" to="/planner/reminders">Add reminder</Link>
      </div>
    </div>
  </header>;
}
