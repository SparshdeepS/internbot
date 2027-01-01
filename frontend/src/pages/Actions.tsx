import { AppWindow, RotateCcw, Send, X } from "lucide-react";
import { api, type Brief } from "../api";
import { Button } from "../ui";

export const act = (id: number, action: string) => () => api("POST", `/internships/${id}/actions`, { action });

/** Every decision that is possible for the current status. */
export function Actions({ job, ready, duplicate, asking, blocked }: { job: Brief; ready?: boolean; duplicate?: boolean; asking?: boolean; blocked?: boolean }) {
  const s = job.status;
  const go = (action: string) => act(job.id, action);
  if (s === "submission_unconfirmed") return (
    <div className="row">
      <Button look="primary" run={go("mark_submitted")} done="Recorded as submitted">The employer received it</Button>
      <Button run={go("mark_not_submitted")} done="Cleared. You can apply again.">It was not received</Button>
    </div>
  );
  if (["submitted", "assessment", "interview", "offer", "employer_rejected"].includes(s)) return (
    <div className="row">
      <span className="soft">Heard back?</span>
      {[["assessment", "Got an assessment"], ["interview", "Got an interview"], ["offer", "Got an offer"], ["employer_rejected", "Turned down"]].filter(([k]) => k !== s).map(([k, l]) => <Button key={k} run={go(k)} done="Updated">{l}</Button>)}
    </div>
  );
  if (["evaluating", "preparing", "applying", "queued", "discovered"].includes(s)) return <p className="soft">The agent is working on this. Nothing to decide yet.</p>;
  if (s === "rejected") return <div className="row"><Button look="primary" run={go("prepare")} done="Queued">Apply anyway</Button><Button icon={RotateCcw} run={go("reevaluate")} done="Evaluating again">Evaluate again</Button></div>;
  if (s === "closed") return null;
  if (duplicate) return (
    <div className="row">
      <Button look="primary" icon={X} run={go("reject")} done="Skipped">Skip this one</Button>
      <Button run={go("mark_submitted")} done="Recorded as submitted">I already applied</Button>
    </div>
  );
  // The person presses submit when the agent may not, or when a CAPTCHA, code or login stands in the way.
  const together = !asking && (blocked || (ready && !job.can_submit));
  return (
    <div className="stack" style={{ gap: 10 }}>
    {together && <p className="soft">Opens the form in a browser window on this agent's computer and fills it in. You check it and press submit.</p>}
    <div className="row">
      {together ? null : ready ? <Button look="primary" icon={Send} run={go("approve")} done="Approved. It will be submitted shortly.">Submit application</Button>
        : !asking && <Button look="primary" icon={RotateCcw} run={go("prepare")} done="Queued">{s === "failed" ? "Try again" : "Prepare application"}</Button>}
      <Button look={together ? "primary" : undefined} icon={AppWindow} title="Opens a browser window on the computer running the agent. It fills the form; you solve any CAPTCHA and press submit." run={go("assist")} done="A browser window will open on the agent's computer.">Finish it with me</Button>
      <Button run={go("mark_submitted")} done="Recorded as submitted">I already applied</Button>
      <Button look="quiet" icon={X} run={go("reject")} done="Skipped">Skip this one</Button>
    </div>
    </div>
  );
}
