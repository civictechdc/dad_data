import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { api } from '../api';
import { AskAi } from '../components/AskAi';
import { MADE_BY, REPO_URL, SITE_NAME, SPONSOR, usePageTitle } from '../site';
import { searchAddress } from '../zip';

const SECTIONS = [
  { id: 'who-for', label: "Who it's for" },
  { id: 'how-to', label: 'How to use it' },
  { id: 'ai', label: 'How to use AI with it' },
  { id: 'who-made', label: 'Who made it' },
];

const READERS = [
  {
    who: 'You are curious about your own elections',
    what: "How many mail ballots were rejected in your county? How many people were taken off the voter list? Look it up by ZIP code and see how similar counties did. You don't need to know anything about election records.",
    link: { label: 'Find your county', to: '/places' },
  },
  {
    who: 'You are a journalist',
    what: 'Find a story to look into. Each finding names the place or pattern that stands out, shows the comparisons for and against it, and says what is still unknown.',
    link: { label: 'Read the findings', to: '/findings' },
  },
  {
    who: 'You are a transparency advocate',
    what: 'See how complete the records are. States and counties get a score for how much of the federal survey they answered, so you can ask about the parts that are missing.',
    link: { label: 'Check record completeness', to: '/topics/records' },
  },
  {
    who: 'You are a data scientist or researcher',
    what: "Skip the cleanup and start from tables that are ready to use in R or Python. Each table's page says where the data came from, what the columns mean and what to watch for.",
    link: { label: 'Open the data library', to: '/data' },
  },
];

const WORDS = [
  { word: 'Similar counties', meaning: 'Counties in the same group by number of voters, and about as rural or urban. Each county page says which group.' },
  { word: 'Higher than most', meaning: 'The number is well above what similar places have. That is not good or bad by itself.' },
  { word: 'Comparison', meaning: 'One way of testing a finding, such as setting a county against its own past. Standing out in more of them makes a stronger finding.' },
  { word: 'No number', meaning: "We don't have it, most often because nobody reported it. It does not mean zero." },
  { word: 'Inconsistent', meaning: 'A reported number conflicts with another official record, fails basic arithmetic (such as more rejections than returns), or matches a documented filing error. We show the number as filed next to the conflicting evidence, and leave it out of rates, totals, and findings.' },
  { word: 'Unusual, not proven wrong', meaning: 'A reported number stands far outside what the office reported in other surveys or comparison records, without enough outside proof to declare it wrong. We still show the rate, with a note beside it. We don\'t call it higher or lower than most, or pick a finding by it.' },
];

const LINK = 'font-semibold text-[var(--blue)] underline';

function Heading({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <h2 id={id} className="font-serif text-[clamp(27px,3.4vw,34px)] leading-tight font-semibold m-0 mb-3">
      {children}
    </h2>
  );
}

function PlaceSearch() {
  const navigate = useNavigate();
  const [text, setText] = useState('');
  return (
    <form
      role="search"
      aria-label="Find a place"
      onSubmit={(e) => {
        e.preventDefault();
        navigate(searchAddress(text));
      }}
      className="flex flex-wrap gap-2.5 max-w-[460px] mt-3"
    >
      <label htmlFor="about-search" className="sr-only">
        ZIP code or county
      </label>
      <input
        id="about-search"
        type="search"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="ZIP code or county"
        className="dd-input flex-1 min-w-[180px]"
      />
      <button type="submit" className="dd-btn dd-btn-primary">
        Search
      </button>
    </form>
  );
}

export function AboutPage() {
  const [home, setHome] = useState<Awaited<ReturnType<typeof api.getHomeSummary>> | null>(null);
  usePageTitle('About this site and how to use it');

  // Only for two numbers in the text, which reads well without them.
  useEffect(() => {
    api.getHomeSummary().then(setHome, () => undefined);
  }, []);

  const steps = [
    {
      title: 'Find your place',
      body: 'Type a ZIP code or a county. Its page has every topic on it, from mail ballots to money.',
      extra: <PlaceSearch />,
    },
    {
      title: 'See how it compares',
      body: 'A number means little alone. So each one is next to the typical number for similar places, with a label such as “Typical” or “Higher than most.”',
    },
    {
      title: 'Follow what you care about',
      body: (
        <>
          Each{' '}
          <Link to="/topics" className={LINK}>
            topic
          </Link>{' '}
          answers one question, such as “Did mail ballots count?” It shows the places that stand out and the rules behind them.
        </>
      ),
    },
    {
      title: 'Look behind a number',
      body: (
        <>
          Press “Show the numbers” for exact figures and sources.{' '}
          <Link to="/how-we-know" className={LINK}>
            How we know
          </Link>{' '}
          explains how we check them.
        </>
      ),
    },
    {
      title: 'Ask the people who know',
      body: 'If something looks odd, ask your local election office about it. Tell them the place, the year and the number. An unusual number is a reason to ask, not proof that anyone did something wrong.',
    },
  ];

  return (
    <div className="py-10 sm:py-12">
      <div className="dd-container space-y-16">
        <header>
          <p className="eyebrow m-0 mb-2">About</p>
          <h1 className="font-serif text-[clamp(32px,4.5vw,48px)] leading-[1.1] font-semibold m-0 mb-4 max-w-[22ch]">
            What is this site, and how do I use it?
          </h1>
          <p className="text-[18px] text-[var(--ink-soft)] m-0 max-w-[68ch] leading-relaxed">
            Finding out who won an election is easy. Finding out how it was run is hard, because the
            records are scattered. This site brings them together, so you can see what happened where
            you live{home && ` in federal elections from ${home.yearSpan.replace('–', ' to ')}`}.
          </p>
          <nav aria-label="On this page" className="mt-5 flex flex-wrap gap-x-6">
            {SECTIONS.map((s) => (
              <Link key={s.id} to={`#${s.id}`} className={`inline-flex items-center min-h-[44px] text-[16px] ${LINK}`}>
                {s.label}
              </Link>
            ))}
          </nav>
        </header>

        <section aria-labelledby="who-for">
          <Heading id="who-for">Who is it for?</Heading>
          <p className="text-[16px] text-[var(--ink-soft)] m-0 mb-6">Anyone who wants elections to be transparent, and wants to use data to look inside them. For example:</p>
          <ul className="list-none m-0 p-0 border-b border-[var(--line-strong)]">
            {READERS.map((r) => (
              <li
                key={r.who}
                className="grid gap-x-8 gap-y-1 py-5 border-t border-[var(--line-strong)] lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_200px] lg:items-baseline"
              >
                <h3 className="font-serif text-[20px] leading-snug font-semibold m-0">{r.who}</h3>
                <p className="text-[16px] text-[var(--ink-soft)] m-0">{r.what}</p>
                <Link to={r.link.to} className={`inline-flex items-center min-h-[44px] lg:min-h-0 text-[15px] lg:justify-self-end ${LINK}`}>
                  {r.link.label}
                </Link>
              </li>
            ))}
          </ul>
          <div className="mt-6 bg-[var(--paper-sunk)] border-l-4 border-[var(--ink)] rounded-r-[6px] p-5 sm:p-6">
            <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">What it can't do</h3>
            <p className="text-[16px] text-[var(--ink-soft)] m-0">
              It can't register you, find your polling place or tell you if your own ballot counted. For
              those things, start at{' '}
              <a href="https://vote.gov/" className={LINK}>
                vote.gov
              </a>
              , the government's site for voters, or ask your local election office. It
              also has no pages about single voters.
            </p>
          </div>
        </section>

        <section aria-labelledby="how-to">
          <Heading id="how-to">How do I use it?</Heading>
          <div className="grid gap-x-14 gap-y-10 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)] mt-6">
            <ol className="list-none m-0 p-0 space-y-7">
              {steps.map((s, i) => (
                <li key={s.title} className="grid grid-cols-[36px_minmax(0,1fr)] gap-x-3">
                  <span className="font-mono-data text-[24px] leading-[1.2] text-[var(--orange-deep)]" aria-hidden="true">
                    {i + 1}
                  </span>
                  <div>
                    <h3 className="font-serif text-[21px] leading-snug font-semibold m-0 mb-1">{s.title}</h3>
                    <p className="text-[16px] text-[var(--ink-soft)] m-0">{s.body}</p>
                    {s.extra}
                  </div>
                </li>
              ))}
            </ol>
            <div className="dd-card p-6 self-start">
              <h3 className="font-serif text-[21px] font-semibold m-0 mb-4">Words you will see</h3>
              <dl className="m-0 space-y-4">
                {WORDS.map((w) => (
                  <div key={w.word}>
                    <dt className="text-[15px] font-semibold">{w.word}</dt>
                    <dd className="m-0 text-[15px] text-[var(--ink-soft)]">{w.meaning}</dd>
                  </div>
                ))}
              </dl>
            </div>
          </div>
        </section>

        <section aria-labelledby="ai">
          <Heading id="ai">How do I use AI with it?</Heading>
          <div className="text-[16px] text-[var(--ink-soft)] mb-6">
            <p className="m-0 mb-3">
              An AI assistant is a website or app where you type a question in your own words and it writes
              back. ChatGPT, Claude, Gemini and Copilot are four of them. Each has a free version.
            </p>
            <p className="m-0">
              On its own, an assistant may not know the numbers on this site, and it may guess. The trick is
              to give it the numbers along with your question. These four steps do that for you.
            </p>
          </div>
          <AskAi />

          <div className="grid gap-x-12 gap-y-8 md:grid-cols-3 mt-10">
            <div>
              <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">Keep talking to it</h3>
              <p className="text-[15px] text-[var(--ink-soft)] m-0 mb-2">You don't have to start over. Reply in the same chat, as you would to a person:</p>
              <ul className="list-disc m-0 pl-5 space-y-1 text-[15px] text-[var(--ink-soft)]">
                <li>“Say that more simply.”</li>
                <li>“Which number is that based on?”</li>
                <li>“What could explain this, other than a mistake?”</li>
                <li>“What can't these numbers tell me?”</li>
              </ul>
            </div>
            <div>
              <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">Check what it says</h3>
              <p className="text-[15px] text-[var(--ink-soft)] m-0">
                AI assistants make mistakes, even with the right numbers in front of them, and they sound just
                as sure when they are wrong. Before you share an answer, find each number on the place's page
                here. If it isn't there, don't rely on it.
              </p>
            </div>
            <div>
              <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">Keep private things private</h3>
              <p className="text-[15px] text-[var(--ink-soft)] m-0">
                The message we write holds only public records. What you type goes to the company that runs the
                assistant, so leave out addresses, ID numbers and anything else you wouldn't want to share.
              </p>
            </div>
          </div>

          <div className="mt-10 pt-6 border-t border-[var(--line-strong)]">
            <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">Want to ask about more than one place?</h3>
            <p className="text-[16px] text-[var(--ink-soft)] m-0">
              Press “Use with AI” at the top of any page. It copies a different message, which sends the assistant
              to {home ? `all ${home.datasetCount} tables` : 'all the tables'} behind this site. It works only with an assistant that can
              open web files and run code, and not all of them can. If yours can't, make a table in{' '}
              <Link to="/explore" className={LINK}>
                Chart and compare
              </Link>
              , download it and attach the file to your question.
            </p>
          </div>
        </section>

        <section aria-labelledby="who-made">
          <Heading id="who-made">Who made it?</Heading>
          <div className="grid gap-x-14 gap-y-8 lg:grid-cols-2 mt-5">
            <div>
              <p className="text-[16px] text-[var(--ink-soft)] m-0">
                {SITE_NAME} was made by{' '}
                <a href={MADE_BY.url} className={LINK}>
                  {MADE_BY.name}
                </a>{' '}
                and sponsored by{' '}
                <a href={SPONSOR.url} className={LINK}>
                  {SPONSOR.name}
                </a>
                . It is not a government site. Who won plays no part in choosing the findings.
              </p>
              <p className="text-[16px] text-[var(--ink-soft)] mt-3 mb-0">
                The site's code and the list of known errors are public.{' '}
                <a href={REPO_URL} className={LINK}>
                  See the code on GitHub
                </a>
                , or{' '}
                <Link to="/how-we-know#mistakes" className={LINK}>
                  tell us about a mistake
                </Link>
                .
              </p>
            </div>
            <div id="built-with-ai">
              <h3 className="font-serif text-[20px] font-semibold m-0 mb-2">Was AI used to build it?</h3>
              <p className="text-[16px] text-[var(--ink-soft)] m-0">
                Yes. AI tools, mainly Claude and Google AI Studio, helped write the code and the wording, and
                helped check the data. The numbers don't come from AI. They come from public records and
                published research, and some are estimates. Nearly all of the code behind them is public, and so are
                the lists of numbers we corrected or marked as inconsistent, with reasons. The sentences about each place and finding are filled in from those numbers by
                fixed rules. No AI writes anything on these pages while you read.
              </p>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
