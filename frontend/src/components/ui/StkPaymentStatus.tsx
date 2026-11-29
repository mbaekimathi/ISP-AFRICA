import { BadgeCheck, CircleX, Loader2, Smartphone } from "lucide-react";

export type StkPhase = "sending" | "waiting" | "paid" | "failed";

function formatElapsed(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const rest = `${seconds % 60}`.padStart(2, "0");
  return `${minutes}:${rest}`;
}

export function StkPaymentStatus({
  phase,
  phone,
  amount,
  elapsed,
  reason,
  receipt,
  name,
  note,
}: {
  phase: StkPhase;
  phone: string;
  amount: string;
  elapsed: number;
  reason?: string;
  receipt?: string;
  name: string;
  note?: string;
}) {
  const headline =
    phase === "paid"
      ? "Payment received"
      : phase === "failed"
        ? "Payment not completed"
        : phase === "sending"
          ? "Sending the M-Pesa prompt"
          : `Waiting for ${name}`;
  const detail =
    phase === "paid"
      ? `KSh ${amount} confirmed${receipt ? ` · receipt ${receipt}` : ""} — access is being extended.`
      : phase === "failed"
        ? reason || "The prompt was declined or expired."
        : phase === "sending"
          ? "Contacting M-Pesa…"
          : `An M-Pesa prompt for KSh ${amount} was sent to ${phone}. Ask ${name} to enter their PIN.`;
  return (
    <div className="stk-watch" role="status" aria-live="polite" data-state={phase}>
      <div className="stk-stage" aria-hidden="true">
        <div className="stk-scene">
          <span className="stk-ring stk-ring-outer" />
          <span className="stk-ring stk-ring-mid" />
          <span className="stk-ring stk-ring-inner" />
          <span className="stk-sweep" />
          <span className="stk-orbit stk-orbit-a">
            <i />
          </span>
          <span className="stk-orbit stk-orbit-b">
            <i />
          </span>
          <span className="stk-orbit stk-orbit-c">
            <i />
          </span>
          <span className="stk-pulse stk-pulse-a" />
          <span className="stk-pulse stk-pulse-b" />
          <span className="stk-shock" />
          <div className="stk-phone">
            <span className="stk-phone-notch" />
            <span className="stk-phone-screen">
              {phase === "paid" ? (
                <BadgeCheck className="h-6 w-6" />
              ) : phase === "failed" ? (
                <CircleX className="h-6 w-6" />
              ) : phase === "sending" ? (
                <Loader2 className="h-6 w-6 animate-spin" />
              ) : (
                <Smartphone className="h-6 w-6" />
              )}
            </span>
          </div>
        </div>
        <span className="stk-shadow" />
      </div>
      <p className="stk-headline">{headline}</p>
      <p className="stk-detail">{detail}</p>
      {note ? <p className="stk-note">{note}</p> : null}
      {phase === "waiting" ? (
        <ol className="stk-steps">
          <li data-done="true">
            <i />
            Prompt sent
          </li>
          <li data-active="true">
            <i />
            Waiting for PIN
          </li>
          <li>
            <i />
            Confirming
          </li>
        </ol>
      ) : null}
      {phase === "waiting" || phase === "sending" ? (
        <div className="stk-timer">
          <span className="stk-timer-dot" />
          {formatElapsed(elapsed)}
        </div>
      ) : null}
    </div>
  );
}
