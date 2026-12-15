// Student exam page: one question at a time, timer, auto-save, auto-submit.
(function () {
  var E = window.EXAM_DATA;
  var answers = Object.assign({}, E.saved);          // {question_id: "A".."D"}
  var index = 0;
  var remaining = E.remaining;
  var submitting = false;

  var qText = document.getElementById("qText");
  var qMeta = document.getElementById("qMeta");
  var qOptions = document.getElementById("qOptions");
  var palette = document.getElementById("palette");
  var saveStatus = document.getElementById("saveStatus");
  var timerEl = document.getElementById("timer");
  var form = document.getElementById("submitForm");
  var answersInput = document.getElementById("answersInput");

  function render() {
    var q = E.questions[index];
    qMeta.textContent = "Question " + (index + 1) + " of " + E.questions.length + "  •  " + q.marks + " mark(s)";
    qText.textContent = q.text;
    qOptions.innerHTML = "";
    ["A", "B", "C", "D"].forEach(function (letter, i) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "option-btn" + (answers[q.id] === letter ? " selected" : "");
      var span = document.createElement("span");
      span.className = "letter";
      span.textContent = letter + ".";
      btn.appendChild(span);
      btn.appendChild(document.createTextNode(q.options[i]));   // textContent-safe
      btn.onclick = function () { choose(q.id, letter); };
      qOptions.appendChild(btn);
    });
    document.getElementById("prevBtn").disabled = index === 0;
    document.getElementById("nextBtn").disabled = index === E.questions.length - 1;
    renderPalette();
  }

  function renderPalette() {
    palette.innerHTML = "";
    E.questions.forEach(function (q, i) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = i + 1;
      if (answers[q.id]) b.classList.add("answered");
      if (i === index) b.classList.add("current");
      b.onclick = function () { index = i; render(); };
      palette.appendChild(b);
    });
    var answered = Object.keys(answers).length;
    document.getElementById("progress").textContent = answered + " / " + E.questions.length + " answered";
  }

  function choose(qid, letter) {
    answers[qid] = letter;
    render();
    saveStatus.textContent = "Saving...";
    fetch(E.saveUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question_id: qid, selected: letter })
    }).then(function (r) { return r.json(); }).then(function (d) {
      saveStatus.textContent = d.ok ? "✓ Saved" : "⚠ Not saved (will retry on submit)";
    }).catch(function () {
      saveStatus.textContent = "⚠ Not saved (will retry on submit)";
    });
  }

  function submitNow() {
    if (submitting) return;                    // blocks double clicks / double submit
    submitting = true;
    answersInput.value = JSON.stringify(answers);
    document.getElementById("submitBtn").disabled = true;
    form.submit();
  }

  document.getElementById("prevBtn").onclick = function () { if (index > 0) { index--; render(); } };
  document.getElementById("nextBtn").onclick = function () { if (index < E.questions.length - 1) { index++; render(); } };
  document.getElementById("submitBtn").onclick = function () {
    var left = E.questions.length - Object.keys(answers).length;
    var msg = left > 0 ? "You have " + left + " unanswered question(s). Submit anyway?" : "Submit your exam now?";
    if (confirm(msg)) submitNow();
  };

  function tick() {
    var m = Math.max(0, Math.floor(remaining / 60)), s = Math.max(0, remaining % 60);
    timerEl.textContent = (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
    if (remaining <= 60) timerEl.classList.add("warn");
    if (remaining <= 0) { timerEl.textContent = "00:00"; submitNow(); return; }   // AUTO SUBMIT
    remaining--;
  }
  tick();
  setInterval(tick, 1000);
  render();
})();
