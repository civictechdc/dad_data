import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { aiMessage, countyFacts, stateFacts, type PlaceFacts } from '../ai-question';
import { api, type AllStatesSummaryResponse, type CountyOption } from '../api';
import { useCopy } from '../use-copy';
import { useLatest } from '../use-latest';
import { ErrorState } from './UiPrimitives';
import { Icon } from './Masthead';
import { trackAction } from '../telemetry';

const QUESTIONS = [
  'What stands out here, and what looks typical?',
  'Can you explain these numbers as if I have never seen election records before?',
  'What should I ask my local election office, and why?',
  'Can you write a short, fair summary that I could share with my neighbors?',
];

const ASSISTANTS = [
  { name: 'ChatGPT', url: 'https://chatgpt.com/' },
  { name: 'Claude', url: 'https://claude.ai/new' },
  { name: 'Gemini', url: 'https://gemini.google.com/app' },
  { name: 'Copilot', url: 'https://copilot.microsoft.com/' },
];

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <li className="grid grid-cols-[28px_minmax(0,1fr)] sm:grid-cols-[44px_minmax(0,1fr)] gap-x-3 p-5 sm:p-6">
      <span className="font-mono-data text-[24px] leading-[1.2] text-[var(--orange-deep)]" aria-hidden="true">
        {n}
      </span>
      <div className="min-w-0">
        <h3 className="font-serif text-[21px] leading-snug font-semibold m-0 mb-3">{title}</h3>
        {children}
      </div>
    </li>
  );
}

/** Writes a message the reader can paste into any AI assistant, with one place's numbers already in it. */
export function AskAi() {
  const [states, setStates] = useState<AllStatesSummaryResponse['states']>([]);
  const [counties, setCounties] = useState<CountyOption[]>([]);
  const [stateAbbr, setStateAbbr] = useState('');
  const [fips, setFips] = useState('');
  const [place, setPlace] = useState<PlaceFacts | null>(null);
  const [question, setQuestion] = useState(QUESTIONS[0]!);
  const [error, setError] = useState<string | null>(null);
  const latestStates = useLatest();
  const latestPlace = useLatest();
  const box = useRef<HTMLTextAreaElement>(null);
  const { result, copy, clear } = useCopy(box);

  const load = () => {
    setError(null);
    if (states.length === 0) latestStates(api.getAllStates(), (all) => setStates(all.states), setError);
    if (!stateAbbr) return;
    if (fips) {
      latestPlace(api.getCountyDetail(fips), (c) => setPlace(countyFacts(c)), setError);
    } else {
      latestPlace(
        api.getStateDetail(stateAbbr),
        (s) => {
          setPlace(stateFacts(s));
          setCounties(s.countyGrid.map((c) => ({ fips: c.fips, name: c.countyName })).sort((a, b) => a.name.localeCompare(b.name)));
        },
        setError,
      );
    }
  };

  useEffect(() => {
    setPlace(null);
    load();
  }, [stateAbbr, fips]);

  const message = place && question.trim() ? aiMessage(place, question, window.location.origin) : null;
  // A message that has changed since it was copied is no longer the one on the clipboard.
  useEffect(clear, [message]);

  if (error) return <ErrorState message={error} onRetry={load} />;

  return (
    <ol className="dd-card list-none m-0 p-0 divide-y divide-[var(--line)]">
      <Step n={1} title="Choose a place">
        <div className="flex flex-wrap gap-4">
          <div className="flex-1 basis-[200px] max-w-[320px]">
            <label htmlFor="ai-state" className="block text-[14px] font-semibold mb-1">
              State
            </label>
            <select
              id="ai-state"
              value={stateAbbr}
              onChange={(e) => {
                setStateAbbr(e.target.value);
                setFips('');
                setCounties([]);
              }}
              className="dd-select w-full"
            >
              <option value="">{states.length > 0 ? 'Pick a state' : 'Loading...'}</option>
              {[...states]
                .sort((a, b) => a.stateName.localeCompare(b.stateName))
                .map((s) => (
                  <option key={s.stateAbbr} value={s.stateAbbr}>
                    {s.stateName}
                  </option>
                ))}
            </select>
          </div>
          {stateAbbr && (
            <div className="flex-1 basis-[200px] max-w-[320px]">
              <label htmlFor="ai-county" className="block text-[14px] font-semibold mb-1">
                County
              </label>
              <select id="ai-county" value={fips} onChange={(e) => setFips(e.target.value)} className="dd-select w-full">
                <option value="">{counties.length > 0 ? 'The whole state' : 'Loading...'}</option>
                {counties.map((c) => (
                  <option key={c.fips} value={c.fips}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>
      </Step>

      <Step n={2} title="Say what you want to know">
        <label htmlFor="ai-question" className="block text-[15px] text-[var(--ink-soft)] mb-2">
          Write it the way you would ask a person. Or tap one of the questions below.
        </label>
        <textarea
          id="ai-question"
          rows={2}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          className="dd-input block w-full max-w-[640px] text-[16px]"
        />
        <ul className="list-none m-0 mt-3 p-0 max-w-[640px]">
          {QUESTIONS.map((q) => (
            <li key={q}>
              <button
                type="button"
                aria-pressed={question === q}
                onClick={() => setQuestion(q)}
                className={`dd-row-link w-full min-h-[44px] px-1 py-2 border-x-0 border-b-0 bg-transparent text-left text-[15px] cursor-pointer ${
                  question === q ? 'font-semibold' : ''
                }`}
              >
                {q}
              </button>
            </li>
          ))}
        </ul>
      </Step>

      <Step n={3} title="Copy your message">
        {message && place ? (
          <>
            <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-3">
              This is your question, with the numbers from{' '}
              <Link to={place.path} className="text-[var(--blue)] underline">
                the {place.name} page
              </Link>{' '}
              added. You don't need to read or change it.
            </p>
            <div className="dd-prompt-frame max-w-[640px] mb-3">
              <textarea id="ai-message" ref={box} aria-label="Your message for an AI assistant" readOnly rows={7} value={message} />
            </div>
            <button
              type="button"
              onClick={() => {
                trackAction({
                  surface: 'ask_ai',
                  action_name: 'copy_citation',
                  item_id: fips || stateAbbr.toLowerCase() || 'place',
                });
                void copy(message);
              }}
              className="dd-btn dd-btn-primary"
            >
              <Icon name={result === 'copied' ? 'done' : 'copy'} />
              Copy the message
            </button>
          </>
        ) : (
          <p className="text-[15px] text-[var(--ink-soft)] m-0">
            {!stateAbbr
              ? 'Pick a state in step 1, and your message will appear here.'
              : !question.trim()
                ? 'Write a question in step 2, and your message will appear here.'
                : 'Getting the numbers...'}
          </p>
        )}
        <p role="status" className="text-[15px] font-medium m-0 mt-2 empty:mt-0">
          {result === 'copied' && 'Copied. Now go to step 4.'}
          {result === 'failed' && 'Your browser blocked copying. The message is selected above, so you can copy it yourself.'}
        </p>
      </Step>

      <Step n={4} title="Paste it into an AI assistant">
        <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-1">Open the one you already use, or pick any of these:</p>
        <p className="flex flex-wrap gap-x-5 m-0 mb-2">
          {ASSISTANTS.map((a) => (
            <a
              key={a.name}
              href={a.url}
              target="_blank"
              rel="noopener noreferrer"
              onClick={() =>
                trackAction({
                  surface: 'ask_ai',
                  action_name: 'ask_ai_open',
                  item_id: a.name.toLowerCase(),
                })
              }
              className="inline-flex items-center gap-1.5 min-h-[44px] text-[16px] font-semibold text-[var(--blue)] underline"
            >
              {a.name}
              <Icon name="open" />
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          ))}
        </p>
        <ul className="list-disc m-0 pl-5 space-y-1 text-[15px] text-[var(--ink-soft)]">
          <li>On a phone, press and hold in the message box, then tap Paste.</li>
          <li>On a computer, click in the message box. Press Ctrl and V together, or ⌘ and V on a Mac.</li>
          <li>Then send it, and the answer appears below.</li>
        </ul>
      </Step>
    </ol>
  );
}
