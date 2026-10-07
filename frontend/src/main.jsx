import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import axios from "axios";
import "./style.css";

const API = "http://localhost:8000/api";

// ============================================================
// LOGIN
// ============================================================

function Login({ onLogin }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);

  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const [faceStep, setFaceStep] = useState(false);
  const [userData, setUserData] = useState(null);

  const videoRef = useRef(null);
  const streamRef = useRef(null);

  async function startCamera() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: true,
        audio: false,
      });

      streamRef.current = stream;

      if (videoRef.current) {
        videoRef.current.srcObject = stream;
      }
    } catch (e) {
      setError("Camera access is required for face verification.");
      setFaceStep(false);
    }
  }

  function stopCamera() {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
  }

  async function handleLogin(e) {
    e.preventDefault();

    if (!username || !password) {
      setError("Please enter username and password.");
      return;
    }

    setLoading(true);
    setError("");

    try {
      const response = await axios.post(`${API}/auth/login`, {
        username,
        password,
      });

      const { access_token, user } = response.data;

      localStorage.setItem("suraksh_token", access_token);
      localStorage.setItem("suraksh_user", JSON.stringify(user));

      axios.defaults.headers.common.Authorization =
        `Bearer ${access_token}`;

      setUserData(user);
      setFaceStep(true);

      await startCamera();
    } catch (e) {
      setError(
        e.response?.data?.detail ||
          "Invalid username or password."
      );
    } finally {
      setLoading(false);
    }
  }

  async function verifyFace() {
    
  if (!videoRef.current) {
    setError("Camera is not ready.");
    return;
  }

  setLoading(true);
  setError("");

  try {
    const video = videoRef.current;

    if (!video.videoWidth || !video.videoHeight) {
      throw new Error("Camera is still loading. Please wait.");
    }

    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;

    const context = canvas.getContext("2d");

    // Capture 3 frames
    const frames = [];

    for (let i = 0; i < 3; i++) {
      context.drawImage(
        video,
        0,
        0,
        canvas.width,
        canvas.height
      );

      const blob = await new Promise((resolve) => {
        canvas.toBlob(resolve, "image/jpeg", 0.9);
      });

      if (!blob) {
        throw new Error("Could not capture camera frame.");
      }

      frames.push(blob);

      // Wait between frames
      if (i < 2) {
        await new Promise((resolve) =>
          setTimeout(resolve, 500)
        );
      }
    }

    // =====================================================
    // STEP 1: LIVENESS CHECK
    // =====================================================

    const livenessForm = new FormData();

    frames.forEach((frame, index) => {
      livenessForm.append(
        "files",
        frame,
        `frame_${index + 1}.jpg`
      );
    });

    await axios.post(
      `${API}/face/liveness`,
      livenessForm
    );

    // =====================================================
    // STEP 2: FACE VERIFICATION
    // =====================================================

    const verifyForm = new FormData();

    verifyForm.append(
      "file",
      frames[2],
      "face-verification.jpg"
    );

    const response = await axios.post(
      `${API}/face/verify`,
      verifyForm
    );

    if (response.data.verified) {
      stopCamera();
      setFaceStep(false);

      onLogin(userData);
    } else {
      setError("Face verification failed.");
    }

  } catch (e) {
    console.error("Face verification error:", e);

    let message = "Face verification failed.";

    const detail = e.response?.data?.detail;

    if (typeof detail === "string") {
      message = detail;
    } else if (detail?.reason) {
      message = detail.reason;
    } else if (detail?.message) {
      message = detail.message;
    } else if (e.message) {
      message = e.message;
    }

    setError(message);
  } finally {
    setLoading(false);
  }
}

  useEffect(() => {
    return () => {
      stopCamera();
    };
  }, []);

  // ----------------------------------------------------------
  // FACE VERIFICATION SCREEN
  // ----------------------------------------------------------

  if (faceStep) {
    return (
      <div className="login-page">
        <div className="login-card">

          <div className="login-brand">
            <div className="brand-mark">S</div>

            <div>
              <h1>Suraksh</h1>
              <p>Secure Question Paper System</p>
            </div>
          </div>

          <div className="login-heading">
            <h2>Face Verification</h2>

            <p>
              Please look directly at the camera to verify
              your identity.
            </p>
          </div>

          <div className="face-camera-box">
            <video
              ref={videoRef}
              autoPlay
              playsInline
              muted
            />
          </div>

          {error && (
            <div className="login-error">
              {error}
            </div>
          )}

          <button
            type="button"
            className="login-button"
            onClick={verifyFace}
            disabled={loading}
          >
            {loading ? "Verifying..." : "Verify Face"}
          </button>

          <button
            type="button"
            className="secondary-button"
            onClick={() => {
              stopCamera();

              setFaceStep(false);
              setUserData(null);

              localStorage.removeItem("suraksh_token");
              localStorage.removeItem("suraksh_user");

              delete axios.defaults.headers.common.Authorization;
            }}
          >
            Back to Login
          </button>

        </div>
      </div>
    );
  }

  // ----------------------------------------------------------
  // USERNAME + PASSWORD LOGIN
  // ----------------------------------------------------------

  return (
    <div className="login-page">
      <div className="login-card">

        <div className="login-brand">
          <div className="brand-mark">S</div>

          <div>
            <h1>Suraksh</h1>
            <p>Secure Question Paper System</p>
          </div>
        </div>

        <div className="login-heading">
          <h2>Welcome back</h2>

          <p>
            Sign in to access your secure dashboard.
          </p>
        </div>

        <form onSubmit={handleLogin}>

          <label>
            Username

            <input
              type="text"
              placeholder="Enter your username"
              value={username}
              onChange={(e) =>
                setUsername(e.target.value)
              }
            />
          </label>

          <label>
            Password

            <div className="password-wrap">

              <input
                type={
                  showPassword
                    ? "text"
                    : "password"
                }
                placeholder="Enter your password"
                value={password}
                onChange={(e) =>
                  setPassword(e.target.value)
                }
              />

              <button
                type="button"
                className="password-toggle"
                onClick={() =>
                  setShowPassword(!showPassword)
                }
              >
                {showPassword ? "Hide" : "Show"}
              </button>

            </div>
          </label>

          {error && (
            <div className="login-error">
              {error}
            </div>
          )}

          <button
            type="submit"
            className="login-button"
            disabled={loading}
          >
            {loading
              ? "Signing in..."
              : "Sign In"}
          </button>

        </form>

        <div className="login-footer">
          <span>Protected access</span>
          <span>•</span>
          <span>Suraksh Security</span>
        </div>

      </div>
    </div>
  );
}

// ============================================================
// QUESTION FORMATTER
// ============================================================

function FormattedQuestion({ question, number }) {
  const formatted = question.formatted || {
    question: question.text,
    options: [],
  };

  return (
    <div className="question-block">

      <div className="question-line">

        <span className="question-number">
          {number}.
        </span>

        <span className="question-text">
          {formatted.question}
        </span>

      </div>

      {formatted.options.length > 0 && (
        <div className="options">

          {formatted.options.map((option) => (
            <div
              className="option"
              key={`${number}-${option.label}`}
            >
              <span className="option-label">
                {option.label}.
              </span>

              <span>
                {option.text}
              </span>
            </div>
          ))}

        </div>
      )}

    </div>
  );
}

// ============================================================
// CENTER OFFICER DASHBOARD
// ============================================================

function CenterOfficerDashboard({ user, onLogout }) {
  const [papers, setPapers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  async function loadPapers() {
    try {
      setLoading(true);
      setError("");

      const response = await axios.get(
        `${API}/center/exam-papers`
      );

      setPapers(
        response.data.exam_papers || []
      );
    } catch (e) {
      setError(
        e.response?.data?.detail ||
          "Could not load assigned exam papers."
      );
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadPapers();
  }, []);

  return (
    <div className="app">

      <header className="app-header">

        <div>
          <h1>Suraksh</h1>
          <p>Secure Question Paper System</p>
        </div>

        <div className="user-area">

          <div className="user-info">
            <strong>{user.username}</strong>
          </div>

          <button
            className="logout-button"
            onClick={onLogout}
          >
            Logout
          </button>

        </div>

      </header>

      <main>

        <section className="card">

          <h2>Center Officer Dashboard</h2>

          <p>
            Welcome, <strong>{user.username}</strong>.
          </p>

          <p className="hint">
            View exam papers assigned to your
            examination center.
          </p>

        </section>

        <section className="card">

          <div className="dashboard-title-row">

            <h2>Assigned Exam Papers</h2>

            <button
              onClick={loadPapers}
              disabled={loading}
            >
              {loading
                ? "Loading..."
                : "Refresh"}
            </button>

          </div>

          {error && (
            <div className="login-error">
              {error}
            </div>
          )}

          {!loading &&
            !error &&
            papers.length === 0 && (
              <div className="hint">
                No exam papers assigned to this
                center.
              </div>
            )}

          {!loading &&
            papers.length > 0 && (

              <div className="paper-table">

                <div className="paper-table-header">
                  <span>Exam</span>
                  <span>Questions</span>
                  <span>Release Time</span>
                  <span>Status</span>
                  <span>Action</span>
                </div>

                {papers.map((paper) => (

                  <div
                    className="paper-table-row"
                    key={paper.assignment_id}
                  >

                    <span>
                      <strong>
                        {paper.exam_name ||
                          "Exam Paper"}
                      </strong>
                    </span>

                    <span>
                      {paper.question_count}
                    </span>

                    <span>
                      {new Date(
                        paper.release_at
                      ).toLocaleString()}
                    </span>

                    <span>
                      {paper.status}
                    </span>

                    <span>

                      <button
                        disabled={
                          paper.status !==
                          "RELEASED"
                        }
                        onClick={() =>
                          alert(
                            `Paper ${paper.paper_id} selected. Secure viewer will be added next.`
                          )
                        }
                      >
                        View Paper
                      </button>

                    </span>

                  </div>

                ))}

              </div>
            )}

        </section>

      </main>

    </div>
  );
}

// ============================================================
// MAIN APP
// ============================================================

function App() {

  const [user, setUser] = useState(() => {

    const savedUser =
      localStorage.getItem(
        "suraksh_user"
      );

    return savedUser
      ? JSON.parse(savedUser)
      : null;
  });

  const [bank, setBank] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [count, setCount] = useState(5);
  const [name, setName] =
    useState("Question Paper");

  const [paper, setPaper] = useState(null);
  const [status, setStatus] = useState("");
  const [loading, setLoading] =
    useState(false);

  const [security, setSecurity] =
    useState(null);

  // ----------------------------------------------------------
  // UPLOAD QUESTION BANK
  // ----------------------------------------------------------

  async function upload(e) {

    const file =
      e.target.files[0];

    if (!file) return;

    setLoading(true);
    setStatus(
      "Reading question bank..."
    );
    setPaper(null);
    setSecurity(null);

    try {

      const fd =
        new FormData();

      fd.append("file", file);

      const r =
        await axios.post(
          `${API}/question-bank/upload`,
          fd
        );

      setBank(r.data);
      setQuestions(
        r.data.questions
      );

      setCount(
        Math.min(
          5,
          r.data.question_count
        )
      );

      setStatus(
        `${r.data.question_count} questions detected.`
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Could not process the file."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // GENERATE PAPER
  // ----------------------------------------------------------

  async function generate() {

    if (!bank) return;

    if (
      count < 1 ||
      count > questions.length
    ) {

      setStatus(
        `Enter a number between 1 and ${questions.length}.`
      );

      return;
    }

    setLoading(true);

    setStatus(
      "Randomly selecting questions from the full question bank..."
    );

    try {

      const r =
        await axios.post(
          `${API}/exam/generate`,
          {
            bank_id: bank.bank_id,
            number_of_questions:
              Number(count),
            exam_name: name,
          }
        );

      setPaper(r.data);

      setStatus(
        "Question paper generated in random order."
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Generation failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // SECURE PAPER
  // ----------------------------------------------------------

  async function securePaper() {

    if (!paper) return;

    setLoading(true);

    setStatus(
      "Encrypting, hashing, signing, and securely storing the paper..."
    );

    try {

      const r =
        await axios.post(
          `${API}/exam/${paper.paper_id}/secure`
        );

      setSecurity(r.data);

      setStatus(
        "Paper encrypted and securely stored."
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Security processing failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // VERIFY PAPER
  // ----------------------------------------------------------

  async function verifyPaper() {

    if (!paper) return;

    setLoading(true);

    setStatus(
      "Verifying SHA-256 hash and ECDSA signature..."
    );

    try {

      const r =
        await axios.post(
          `${API}/exam/${paper.paper_id}/verify`
        );

      setStatus(
        r.data.valid
          ? "Integrity and digital signature verified."
          : r.data.reason
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "Verification failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // SECURE DOWNLOAD
  // ----------------------------------------------------------

  async function secureDownload() {

    if (!paper || !security) return;

    window.open(
      `${API}/exam/${paper.paper_id}/secure-download`,
      "_blank"
    );
  }

  // ----------------------------------------------------------
  // PDF
  // ----------------------------------------------------------

  async function pdf() {

    if (!paper) return;

    setLoading(true);
    setStatus("Generating PDF...");

    try {

      const r =
        await axios.post(
          `${API}/exam/${paper.paper_id}/generate-pdf`
        );

      window.open(
        `http://localhost:8000${r.data.download_url}`,
        "_blank"
      );

      setStatus(
        "PDF generated successfully."
      );

    } catch (e) {

      setStatus(
        e.response?.data?.detail ||
          "PDF generation failed."
      );

    } finally {

      setLoading(false);

    }
  }

  // ----------------------------------------------------------
  // LOGOUT
  // ----------------------------------------------------------

  function logout() {

    localStorage.removeItem(
      "suraksh_token"
    );

    localStorage.removeItem(
      "suraksh_user"
    );

    delete axios
      .defaults
      .headers
      .common
      .Authorization;

    setUser(null);
  }

  // ----------------------------------------------------------
  // LOGIN PAGE
  // ----------------------------------------------------------

  if (!user) {
    return (
      <Login
        onLogin={setUser}
      />
    );
  }

  // ----------------------------------------------------------
  // CENTER OFFICER
  // ----------------------------------------------------------

  if (
    user.role ===
    "CENTER_OFFICER"
  ) {

    return (
      <CenterOfficerDashboard
        user={user}
        onLogout={logout}
      />
    );
  }

  // ----------------------------------------------------------
  // CONTROLLER DASHBOARD
  // ----------------------------------------------------------

  return (

    <div className="app">

      <header className="app-header">

        <div>
          <h1>Suraksh</h1>
          <p>
            Secure Question Paper System
          </p>
        </div>

        <div className="user-area">

          <div className="user-info">
            <strong>
              {user.username}
            </strong>
          </div>

          <button
            className="logout-button"
            onClick={logout}
          >
            Logout
          </button>

        </div>

      </header>

      <main>

        <section className="card">

          <h2>
            1. Upload Question Bank
          </h2>

          <p>
            Upload a PPTX or PDF containing
            your existing questions.
          </p>

          <input
            type="file"
            accept=".pptx,.pdf"
            onChange={upload}
          />

          {bank && (

            <div className="success">

              <b>{bank.filename}</b>

              <span>
                {questions.length}
                {" "}
                questions detected
              </span>

            </div>
          )}

        </section>

        <section className="card">

          <h2>
            2. Generate Question Paper
          </h2>

          <label>

            Exam Name

            <input
              value={name}
              onChange={(e) =>
                setName(e.target.value)
              }
            />

          </label>

          <label>

            Number of Questions

            <input
              type="number"
              min="1"
              max={
                questions.length || 1
              }
              value={count}
              onChange={(e) =>
                setCount(
                  Number(e.target.value)
                )
              }
            />

          </label>

          <p className="hint">
            Questions are randomly selected
            from the entire uploaded question
            bank and shown in a random order.
          </p>

          <button
            disabled={!bank || loading}
            onClick={generate}
          >
            {loading
              ? "Processing..."
              : "Generate Question Paper"}
          </button>

        </section>

        {questions.length > 0 && (

          <section className="card">

            <h2>
              Questions Found in File
            </h2>

            <div className="list">

              {questions.map(
                (q, i) => (

                  <FormattedQuestion
                    key={q.id}
                    number={i + 1}
                    question={{
                      text: q.text,
                      formatted:
                        q.formatted,
                    }}
                  />

                )
              )}

            </div>

          </section>
        )}

        {paper && (

          <section className="card">

            <h2>
              3. Generated Question Paper
            </h2>

            <div className="paper">

              <h3>
                {paper.exam_name}
              </h3>

              {paper.questions.map(
                (q) => (

                  <FormattedQuestion
                    key={q.number}
                    number={q.number}
                    question={q}
                  />

                )
              )}

            </div>

            <div className="button-row">

              <button
                disabled={loading}
                onClick={pdf}
              >
                Generate PDF
              </button>

              <button
                disabled={loading}
                onClick={securePaper}
              >
                Encrypt & Secure Store
              </button>

            </div>

            {security && (

              <div className="security-panel">

                <h3>
                  Security Processing Complete
                </h3>

                <p>
                  <b>Encryption:</b>{" "}
                  {security.encryption_algorithm}
                </p>

                <p>
                  <b>Hash:</b>{" "}
                  {security.hash}
                </p>

                <p>
                  <b>Signature:</b>{" "}
                  {security.signature_algorithm}
                </p>

                <p>
                  <b>Storage:</b>{" "}
                  {security.storage}
                </p>

                <p>
                  <b>Metadata:</b>{" "}
                  {security.metadata}
                </p>

                <div className="button-row">

                  <button
                    disabled={loading}
                    onClick={verifyPaper}
                  >
                    Verify Integrity
                  </button>

                  <button
                    disabled={loading}
                    onClick={secureDownload}
                  >
                    Secure Download
                  </button>

                </div>

              </div>
            )}

          </section>
        )}

      </main>

      {status && (

        <div className="status">
          {status}
        </div>

      )}

    </div>
  );
}

// ============================================================
// REACT START
// ============================================================

createRoot(
  document.getElementById("root")
).render(
  <App />
);