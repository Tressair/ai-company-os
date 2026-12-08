"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Button, ErrorNote, inputCls, useAction } from "@/components/ui";

export default function LoginPage() {
  const router = useRouter();
  const [token, setToken] = useState("");
  const [code, setCode] = useState("");
  const [twoStep, setTwoStep] = useState(false);
  const { busy, error, run } = useAction();

  // Two-step sign-in (phase 6.6): ask for the 6-digit code only when the API has it switched on.
  useEffect(() => {
    api<{ two_step: boolean }>("/auth/options").then((o) => setTwoStep(o.two_step)).catch(() => setTwoStep(false));
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const ok = await run(() => api("/auth/login", { method: "POST", json: twoStep ? { token, code } : { token } }));
    setToken("");
    setCode("");
    if (ok) router.replace("/");
  }

  return (
    <div className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="glass w-full max-w-sm space-y-5 p-7 animate-fade-in">
        <div className="flex items-center gap-3">
          <span className="grid h-11 w-11 place-items-center rounded-xl bg-gradient-to-br from-blue-500 via-cyan-400 to-violet-500 font-bold text-navy-950">AI</span>
          <div>
            <h1 className="text-lg font-semibold text-white">AI Company OS</h1>
            <p className="text-xs text-slate-400">Founder sign-in</p>
          </div>
        </div>
        <label className="block space-y-1.5">
          <span className="text-sm text-slate-300">Founder token</span>
          <input
            type="password"
            autoComplete="current-password"
            autoFocus
            value={token}
            onChange={(e) => setToken(e.target.value)}
            className={inputCls}
            placeholder="from FOUNDER_TOKEN in your .env"
          />
        </label>
        {twoStep && (
          <label className="block space-y-1.5">
            <span className="text-sm text-slate-300">Code from your authenticator app</span>
            <input
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6}"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
              className={inputCls}
              placeholder="6 digits"
            />
          </label>
        )}
        <ErrorNote error={error} />
        <Button type="submit" busy={busy} disabled={!token || (twoStep && code.length !== 6)} className="w-full">Sign in</Button>
        <p className="text-xs leading-relaxed text-slate-500">
          The token is checked once. Your browser then keeps a signed session cookie (7 days) that scripts on the page cannot read.
        </p>
      </form>
    </div>
  );
}
