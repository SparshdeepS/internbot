import { Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { api, useApi } from "../api";
import { ago, show } from "../format";
import { Area, Button, Empty, Field, List, Loading, Problem, Text } from "../ui";

interface Resume { id: number; name: string; filename: string; keywords: string[]; is_default: boolean; created_at: string }
interface Saved { id: number; question: string; answer: unknown; company: string; uses: number; updated_at: string }

export function DocumentsPage() {
  const resumes = useApi<Resume[]>("/resumes");
  const answers = useApi<Saved[]>("/answers");
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [keywords, setKeywords] = useState<string[]>([]);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [round, setRound] = useState(0);
  const [edit, setEdit] = useState<{ id: number; text: string } | null>(null);
  const [find, setFind] = useState("");
  const upload = async () => {
    const body = new FormData();
    body.append("file", file!); body.append("name", name || file!.name.replace(/\.pdf$/i, "")); body.append("keywords", keywords.join(","));
    await api("POST", "/resumes", body);
    setFile(null); setName(""); setKeywords([]); setRound(round + 1);
  };
  const shown = answers.data?.filter((a) => `${a.question} ${show(a.answer)} ${a.company}`.toLowerCase().includes(find.toLowerCase()));
  return (
    <div className="stack">
      <div className="head" style={{ marginBottom: 0 }}><div><h1>Résumés and answers</h1><p>The agent picks the résumé whose keywords fit the role best, and uses the default when none stands out.</p></div></div>
      <div className="lead">
        <section className="panel"><div className="top"><h2>Résumés</h2></div>
          {resumes.error && <Problem text={resumes.error} retry={resumes.reload} />}
          {!resumes.data ? !resumes.error && <Loading rows={3} /> : resumes.data.length === 0 ? <Empty title="No résumé yet"><p>Upload a PDF. Without one, forms that require a résumé go to “Needs you”.</p></Empty> : (
            <ul className="list">{resumes.data.map((r) => (
              <li key={r.id}><div><a href={`/api/resumes/${r.id}/file`} target="_blank" rel="noreferrer">{r.name}</a>{r.is_default && <span className="dim">, default</span>}<p className="soft">{r.keywords.length ? `For roles mentioning ${r.keywords.join(", ")}` : "No keywords"}</p></div>
                <span className="row" style={{ flexWrap: "nowrap" }}>{!r.is_default && <Button run={() => api("PATCH", `/resumes/${r.id}`, { is_default: true })} done="Default changed">Make default</Button>}<Button look="quiet" icon={Trash2} aria-label={`Delete ${r.name}`} run={async () => { if (confirm(`Delete “${r.name}”? Copies already sent with applications are kept.`)) await api("DELETE", `/resumes/${r.id}`); }} /></span></li>
            ))}</ul>
          )}
        </section>
        <section className="panel stack" key={round}><h2>Add a résumé</h2>
          <Field label="PDF file" hint="Up to 10 MB, with selectable text">{(id) => <input id={id} type="file" accept="application/pdf" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />}</Field>
          <Text label="Name" value={name} set={setName} placeholder="Backend résumé" /><List label="Use it for roles mentioning" value={keywords} set={setKeywords} hint="Separate with commas, for example backend, api" />
          <div><Button look="primary" icon={Upload} disabled={!file} run={upload} done="Résumé added">Upload</Button></div>
        </section>
      </div>
      <section className="panel"><div className="top"><h2>Saved answers</h2>{!!answers.data?.length && <input type="search" aria-label="Search saved answers" placeholder="Search" style={{ width: 220 }} value={find} onChange={(e) => setFind(e.target.value)} />}</div>
        {answers.error && <Problem text={answers.error} retry={answers.reload} />}
        {!shown ? !answers.error && <Loading rows={3} /> : shown.length === 0 ? <p className="dim">{find ? "No saved answer matches." : "Answers you give under “Needs you” are saved here and reused."}</p> : (
          <ul className="list">{shown.map((a) => (
            <li key={a.id}><div style={{ flex: 1 }}><b>{a.question}</b><p className="dim">{a.company ? `Only for ${a.company}` : "Every employer"}, used {a.uses} {a.uses === 1 ? "time" : "times"}, updated {ago(a.updated_at)}</p>
              {edit?.id === a.id ? <div className="stack tight" style={{ marginTop: 8 }}><Area label="Answer" value={edit.text} set={(text) => setEdit({ id: a.id, text })} /><div className="row"><Button look="primary" run={async () => { await api("PUT", `/answers/${a.id}`, { question: a.question, answer: Array.isArray(a.answer) ? edit.text.split("\n").filter(Boolean) : edit.text }); setEdit(null); }} done="Saved">Save</Button><Button look="quiet" onClick={() => setEdit(null)}>Cancel</Button></div></div> : <p className="soft" style={{ whiteSpace: "pre-wrap" }}>{show(a.answer)}</p>}</div>
              {edit?.id !== a.id && <span className="row" style={{ flexWrap: "nowrap" }}>{typeof a.answer !== "boolean" && <Button look="quiet" onClick={() => setEdit({ id: a.id, text: Array.isArray(a.answer) ? a.answer.join("\n") : String(a.answer) })}>Edit</Button>}<Button look="quiet" icon={Trash2} aria-label="Delete answer" run={() => api("DELETE", `/answers/${a.id}`)} done="Deleted" /></span>}</li>
          ))}</ul>
        )}
      </section>
      <section className="panel stack"><h2>Add an answer</h2>
        <Text label="Question" value={question} set={setQuestion} placeholder="Why do you want to work at {company}?" hint="Write {company} where a form would name the employer. The answer then works everywhere." /><Area label="Answer" value={answer} set={setAnswer} />
        <div><Button look="primary" disabled={question.length < 3 || !answer} run={async () => { await api("POST", "/answers", { question, answer }); setQuestion(""); setAnswer(""); }} done="Answer saved">Save answer</Button></div>
      </section>
    </div>
  );
}
