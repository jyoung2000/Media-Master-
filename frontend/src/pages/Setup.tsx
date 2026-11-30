import { lazy, Suspense, useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, keys } from "../lib/api";
import { useSaveRegistry } from "../lib/saveRegistry";
import FoldersCard from "../components/FoldersCard";
import "../styles_history_settings.css"; // the cards' rows and radio buttons (Settings imports it too; the wizard loads on its own)

const SourcesCards = lazy(() => import("../components/SourcesCards"));

/** First-run wizard (UI_SPEC §1; was SPEC §11.1): account → folders → sources → preview run. */
const STEPS = ["Account", "Folders", "Sources", "Preview run"];

export default function Setup() {
  const [params, setParams] = useSearchParams();
  const step = Math.min(Math.max(Number(params.get("step") ?? 1), 1), STEPS.length);
  const navigate = useNavigate();
  const next = () => (step < STEPS.length ? setParams({ step: String(step + 1) }) : navigate("/", { replace: true }));

  return (
    <div className="center">
      <div className="card wide">
        <ol className="steps" aria-label="Setup steps">
          {STEPS.map((s, i) => (
            <li key={s} aria-current={i + 1 === step ? "step" : undefined} className={i + 1 < step ? "done" : ""}>
              {s}
            </li>
          ))}
        </ol>
        {step === 1 ? (
          <AccountStep onDone={next} />
        ) : step === 2 ? (
          <FoldersStep onNext={next} />
        ) : step === 3 ? (
          <SourcesStep onNext={next} />
        ) : (
          <LaterStep step={step} onNext={next} />
        )}
      </div>
    </div>
  );
}

function AccountStep({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [apiKey, setApiKey] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: () =>
      api<{ username: string; api_key: string }>("/setup", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      }),
    onSuccess: (r) => setApiKey(r.api_key),
  });
  const mismatch = confirm.length > 0 && confirm !== password;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!mismatch) create.mutate();
  };
  const finish = async () => {
    // Switch the app to the signed-in tree before leaving step 1.
    await qc.invalidateQueries({ queryKey: keys.me });
    await qc.invalidateQueries({ queryKey: keys.setup });
    onDone();
  };

  if (apiKey) {
    return (
      <div>
        <h1>Account created</h1>
        <p>This API key lets scripts call mediamaster with the <code>X-Api-Key</code> header. It is shown only once; you can make a new one later.</p>
        <pre className="secret">{apiKey}</pre>
        <button type="button" onClick={finish}>
          Next
        </button>
      </div>
    );
  }
  return (
    <form onSubmit={submit}>
      <h1>Create the admin account</h1>
      <p className="muted">mediamaster has one account. You will use it to sign in.</p>
      <label>
        Username
        <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
      </label>
      <label>
        Password (at least 8 characters)
        <input
          type="password"
          autoComplete="new-password"
          minLength={8}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
      </label>
      <label>
        Repeat password
        <input
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
          aria-invalid={mismatch}
          required
        />
      </label>
      {mismatch && <p className="error">The passwords do not match.</p>}
      {create.isError && (
        <p className="error" role="alert">
          {create.error.message}
        </p>
      )}
      <button type="submit" disabled={create.isPending || mismatch}>
        {create.isPending ? "Creating…" : "Create account"}
      </button>
    </form>
  );
}

const LATER: Record<number, { title: string; body: string }> = {
  4: {
    title: "Preview run",
    body: "mediaMaster now looks through your folders and shows where each file would go, without changing any file. Preview mode stays on until you turn it off in Settings › Advanced.",
  },
};

/** Wizard step 2 reuses the Settings Folders card (UI_SPEC §1). */
function FoldersStep({ onNext }: { onNext: () => void }) {
  const { reg, dirty, saveAll, saving, note, failed } = useSaveRegistry();
  const go = async () => {
    if (!dirty || (await saveAll())) onNext();
  };
  return (
    <div className="mm-cards">
      <h1>Folders</h1>
      <FoldersCard reg={reg} />
      <div className="mm-savebar">
        <span role="status" className={failed ? "mm-result" : "mm-muted"}>{note}</span>
        <button type="button" className="mm-btn" onClick={onNext}>Skip for now</button>
        <button type="button" className="mm-primary" disabled={saving} onClick={go}>
          {dirty ? "Save and continue" : "Next"}
        </button>
      </div>
    </div>
  );
}

/** Wizard step 3 reuses the Settings Sources and API keys cards (UI_SPEC §1). */
function SourcesStep({ onNext }: { onNext: () => void }) {
  return (
    <div>
      <h1>Sources</h1>
      <p className="muted">Pick which sources identify your media. You can change this later in Settings.</p>
      <Suspense fallback={<p className="muted">Loading sources…</p>}>
        <SourcesCards />
      </Suspense>
      <p>
        <button type="button" onClick={onNext}>
          Next
        </button>
      </p>
    </div>
  );
}

function LaterStep({ step, onNext }: { step: number; onNext: () => void }) {
  const info = LATER[step];
  return (
    <div>
      <h1>{info.title}</h1>
      <p className="muted">{info.body}</p>
      <button type="button" onClick={onNext}>
        {step === STEPS.length ? "Finish" : "Next"}
      </button>
    </div>
  );
}
