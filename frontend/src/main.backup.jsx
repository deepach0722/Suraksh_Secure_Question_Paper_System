import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import axios from "axios";
import "./style.css";

const API = "http://localhost:8000/api";

function FormattedQuestion({ question, number }) {
  const formatted = question.formatted || { question: question.text, options: [] };
  return (
    <div className="question-block">
      <div className="question-line">
        <span className="question-number">{number}.</span>
        <span className="question-text">{formatted.question}</span>
      </div>
      {formatted.options.length > 0 && (
        <div className="options">
          {formatted.options.map((option) => (
            <div className="option" key={`${number}-${option.label}`}>
              <span className="option-label">{option.label}.</span>
              <span>{option.text}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function App() {
  const [bank, setBank] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [count, setCount] = useState(5);
  const [name, setName] = useState("Question Paper");
  const [paper, setPaper] = useState(null);
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(false);
  const [security, setSecurity] = useState(null);

  async function upload(e) {
    const file = e.target.files[0];
    if (!file) return;
    setLoading(true);
    setStatus("Reading question bank...");
    setPaper(null);
    setSecurity(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await axios.post(`${API}/question-bank/upload`, fd);
      setBank(r.data);
      setQuestions(r.data.questions);
      setCount(Math.min(5, r.data.question_count));
      setStatus(`${r.data.question_count} questions detected.`);
    } catch (e) {
      setStatus(e.response?.data?.detail || "Could not process the file.");
    } finally {
      setLoading(false);
    }
  }

  async function generate() {
    if (!bank) return;
    if (count < 1 || count > questions.length) {
      setStatus(`Enter a number between 1 and ${questions.length}.`);
      return;
    }
    setLoading(true);
    setStatus("Randomly selecting questions from the full question bank...");
    try {
      const r = await axios.post(`${API}/exam/generate`, {
        bank_id: bank.bank_id,
        number_of_questions: Number(count),
        exam_name: name,
      });
      setPaper(r.data);
      setStatus("Question paper generated in random order.");
    } catch (e) {
      setStatus(e.response?.data?.detail || "Generation failed.");
    } finally {
      setLoading(false);
    }
  }

  async function securePaper() {
    if (!paper) return;
    setLoading(true);
    setStatus("Encrypting, hashing, signing, and securely storing the paper...");
    try {
      const r = await axios.post(`${API}/exam/${paper.paper_id}/secure`);
      setSecurity(r.data);
      setStatus("Paper encrypted and securely stored.");
    } catch (e) {
      setStatus(e.response?.data?.detail || "Security processing failed.");
    } finally {
      setLoading(false);
    }
  }

  async function verifyPaper() {
    if (!paper) return;
    setLoading(true);
    setStatus("Verifying SHA-256 hash and ECDSA signature...");
    try {
      const r = await axios.post(`${API}/exam/${paper.paper_id}/verify`);
      setStatus(r.data.valid ? "Integrity and digital signature verified." : r.data.reason);
    } catch (e) {
      setStatus(e.response?.data?.detail || "Verification failed.");
    } finally {
      setLoading(false);
    }
  }

  async function secureDownload() {
    if (!paper || !security) return;
    window.open(`${API}/exam/${paper.paper_id}/secure-download`, "_blank");
  }

  async function pdf() {
    if (!paper) return;
    setLoading(true);
    setStatus("Generating PDF...");
    try {
      const r = await axios.post(`${API}/exam/${paper.paper_id}/generate-pdf`);
      window.open(`http://localhost:8000${r.data.download_url}`, "_blank");
      setStatus("PDF generated successfully.");
    } catch (e) {
      setStatus(e.response?.data?.detail || "PDF generation failed.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="app">
      <header>
        <h1>Suraksh</h1>
        <p>Simple Random Question Paper Generator</p>
      </header>

      <main>
        <section className="card">
          <h2>1. Upload Question Bank</h2>
          <p>Upload a PPTX or PDF containing your existing questions.</p>
          <input type="file" accept=".pptx,.pdf" onChange={upload} />
          {bank && (
            <div className="success">
              <b>{bank.filename}</b>
              <span>{questions.length} questions detected</span>
            </div>
          )}
        </section>

        <section className="card">
          <h2>2. Generate Question Paper</h2>
          <label>
            Exam Name
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            Number of Questions
            <input
              type="number"
              min="1"
              max={questions.length || 1}
              value={count}
              onChange={(e) => setCount(Number(e.target.value))}
            />
          </label>
          <p className="hint">
            Questions are randomly selected from the entire uploaded question bank and shown in a random order.
          </p>
          <button disabled={!bank || loading} onClick={generate}>
            {loading ? "Processing..." : "Generate Question Paper"}
          </button>
        </section>

        {questions.length > 0 && (
          <section className="card">
            <h2>Questions Found in File</h2>
            <div className="list">
              {questions.map((q, i) => (
                <FormattedQuestion
                  key={q.id}
                  number={i + 1}
                  question={{ text: q.text, formatted: q.formatted }}
                />
              ))}
            </div>
          </section>
        )}

        {paper && (
          <section className="card">
            <h2>3. Generated Question Paper</h2>
            <div className="paper">
              <h3>{paper.exam_name}</h3>
              {paper.questions.map((q) => (
                <FormattedQuestion key={q.number} number={q.number} question={q} />
              ))}
            </div>
            <div className="button-row">
              <button disabled={loading} onClick={pdf}>Generate PDF</button>
              <button disabled={loading} onClick={securePaper}>Encrypt & Secure Store</button>
            </div>
            {security && (
              <div className="security-panel">
                <h3>Security Processing Complete</h3>
                <p><b>Encryption:</b> {security.encryption_algorithm}</p>
                <p><b>Hash:</b> {security.hash}</p>
                <p><b>Signature:</b> {security.signature_algorithm}</p>
                <p><b>Storage:</b> {security.storage}</p>
                <p><b>Metadata:</b> {security.metadata}</p>
                <div className="button-row">
                  <button disabled={loading} onClick={verifyPaper}>Verify Integrity</button>
                  <button disabled={loading} onClick={secureDownload}>Secure Download</button>
                </div>
              </div>
            )}
          </section>
        )}
      </main>

      {status && <div className="status">{status}</div>}
    </div>
  );
}

createRoot(document.getElementById("root")).render(<App />);
