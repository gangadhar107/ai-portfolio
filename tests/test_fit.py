"""The resume check: what's counted in code, and what is sent to the AI."""

from unittest.mock import patch

import pytest

from services.ai import AIError
from services.fit import evaluator
from services.fit.evaluator import EvaluatorFailedError, EvaluatorInvalidError, _find, evaluate_fit

JD = "Must have SQL, dbt, A/B testing and Looker dashboards. Nice to have: Python."
RESUME = """Asha Demo
asha.demo@example.com | +91 98765 43210
EXPERIENCE
Analyst, 2021 - 2023: wrote SQL and ran split testing for a team of 12
EDUCATION
SKILLS
SQL, Python, Looker dashboard
"""


def skill(name, *also):
    return {"skill": name, "also_called": list(also)}


def answer(**changes):
    judged = {"score": 10, "reasons": ["a"], "weaknesses": ["b"]}
    return {
        "must_have": [skill("SQL"), skill("dbt"), skill("A/B testing", "split testing"), skill("Looker dashboards")],
        "nice_to_have": [skill("Python")],
        "experience_relevance": judged, "impact_quantification": judged, "customization_signal": judged,
        "dealbreaker_gaps": [], "missed_opportunities": [], "rewrite_suggestions": ["Rewrite"],
        "recommendation_reasoning": "Reason", **changes,
    }


def check(resume=RESUME, **changes):
    with patch.object(evaluator, "ask_ai", return_value=answer(**changes)) as ask:
        return evaluate_fit(JD, resume), ask.call_args[0][0]


@pytest.mark.parametrize("term, text, expected", [
    ("SQL", "MySQL and NoSQL", False),
    ("SQL", "Python/SQL.", True),
    ("Java", "JavaScript", False),
    ("C++", "C++, C#", True),
    ("C", "C++ only", False),
    ("R", "R&D team", False),
    ("R", "Python, R, SQL", True),
    ("Go", "go to market", False),
    ("A/B testing", "ran A/B\ntesting", True),
    ("A/B testing", "AB testing", True),
    ("dashboards", "a dashboard", True),
    ("stakeholder", "stakeholders", True),
    ("Power BI", "PowerBI", True),
    ("business analysis", "Business Analysis", True),
    ("", "anything", False),
])
def test_finding_a_term(term, text, expected):
    assert _find(term, text) is expected


def test_keywords_are_checked_in_the_resume_not_taken_from_the_ai():
    result, _ = check()
    found = {s["skill"]: s["found"] for s in result["keywords"]["must_have"]}
    assert found == {"SQL": "SQL", "dbt": None, "A/B testing": "split testing", "Looker dashboards": "Looker dashboards"}
    # 3 of 4 must-haves for 20 points, and 1 of 1 nice-to-haves for 10
    assert result["categories"]["keyword_skills_match"]["score"] == 25


def test_skills_the_job_never_mentions_are_dropped():
    result, _ = check(must_have=[skill("SQL"), skill("Kubernetes")], nice_to_have=[skill("sql")])
    assert [s["skill"] for s in result["keywords"]["must_have"]] == ["SQL"]
    assert result["keywords"]["nice_to_have"] == []


POST = """Summary
Join a team that loves data.
Responsibilities
Work with testers on UAT
Minimum Qualifications
Good SQL skills
Reports in Excel
**Preferred Qualifications:**
Python scripting, Kafka or Linux
Familiarity with UAT
Benefits
Free Tableau lessons
"""


def test_headings_decide_what_is_required():
    listed = [skill("SQL"), skill("Kafka"), skill("Linux/Unix", "Linux"), skill("UAT"), skill("Tableau")]
    must, nice = evaluator.sort_by_heading(listed, [skill("Excel"), skill("Python")], POST)
    # Tableau is under neither heading, so it stays where the AI put it.
    assert [s["skill"] for s in must] == ["SQL", "Tableau", "Excel"]
    assert [s["skill"] for s in nice] == ["Kafka", "Linux/Unix", "UAT", "Python"]


@pytest.mark.parametrize("line, section", [
    ("Nice to have: dbt", "preferred"), ("Good-to-have skills", "preferred"), ("Bonus points if you have", "preferred"),
    ("Requirements:", "required"), ("Skills & Experience", "required"), ("What you\u2019ll need", "required"),
    ("Experience with Tableau is preferred", "other"), ("Preferred candidates live in Pune", "other"),
])
def test_heading_lines(line, section):
    assert "dbt" in evaluator.jd_sections(f"Intro\n{line}\ndbt")[section]


def test_no_headings_keeps_the_ai_choice():
    must, nice = [skill("SQL")], [skill("dbt")]
    assert evaluator.sort_by_heading(must, nice, "We use SQL and dbt every day.") == (must, nice)


def test_preferred_skills_are_not_dealbreakers():
    must, nice = [{"skill": "SQL"}], [{"skill": "Kafka"}, {"skill": "Linux/Unix"}]
    gaps = ["No Kafka", "Unix command line", "Weak SQL for Kafka data", "No degree"]
    assert evaluator.required_gaps(gaps, must, nice) == ["Weak SQL for Kafka data", "No degree"]


def test_the_same_skill_counts_once_and_soft_skills_do_not_count():
    jd = "Communication, analytical mindset, Python, Python scripting, API integrations, UAT processes, SQL, SQL Server"
    listed = [skill(name) for name in jd.split(", ")] + [skill("API integration")]
    checked = evaluator.check_skills(listed, jd, "Python and UAT", set())
    assert [(s["skill"], s["found"]) for s in checked] == [
        ("Python", "Python"), ("API integrations", None), ("UAT processes", "UAT"), ("SQL", None), ("SQL Server", None)]


def test_words_around_a_skill_do_not_hide_it():
    jd = ("Hands-on SQL, Python for analysis, python coding experience, strong dbt skills, Visual Basic, "
          "1–2 years experience, Boundary-less ownership, grit, continuous learning")
    checked = evaluator.check_skills([skill(name) for name in jd.split(", ")], jd, "SQL and Python", set())
    assert [(s["skill"], s["found"]) for s in checked] == [
        ("Hands-on SQL", "SQL"), ("Python for analysis", "Python"), ("strong dbt skills", None), ("Visual Basic", None)]


def test_a_long_wish_list_does_not_drown_out_the_requirements():
    must, nice = [{"skill": "SQL", "found": "SQL"}], [{"skill": str(n), "found": None} for n in range(15)]
    assert evaluator._score_keywords(must, nice)["score"] == 20
    assert evaluator._score_keywords(must, [])["score"] == 30


def test_total_is_the_sum_and_scores_stay_in_range():
    result, _ = check(experience_relevance={"score": 99, "reasons": [], "weaknesses": []},
                      customization_signal={"score": -5, "reasons": [], "weaknesses": []})
    scores = {key: category["score"] for key, category in result["categories"].items()}
    assert scores["experience_relevance"] == 25
    assert scores["customization_signal"] == 0
    assert result["total_score"] == sum(scores.values())


def test_structure_is_counted():
    result, _ = check()
    assert result["categories"]["structure_readability"]["score"] == 12  # everything except the length
    result, _ = check(resume="I know SQL and worked from 2021 - 2023 in many places")
    assert "No phone number found" in result["categories"]["structure_readability"]["weaknesses"]


def test_contact_details_are_not_sent_to_the_ai():
    _, prompt = check()
    assert "asha.demo" not in prompt and "98765" not in prompt
    assert "2021 - 2023" in prompt


def test_joined_letters_from_pdfs_are_read():
    result, _ = check(resume=RESUME.replace("Looker dashboard", "workflow e\ufb03ciency"))
    assert result["total_score"]
    assert _find("efficiency", evaluator.unicodedata.normalize("NFKC", "e\ufb03ciency"))


def test_unusable_answers():
    with pytest.raises(EvaluatorInvalidError, match="missing_keys"):
        check(must_have=None)
    with pytest.raises(EvaluatorInvalidError, match="no_skills_in_jd"):
        check(must_have=[], nice_to_have=[])
    with patch.object(evaluator, "ask_ai", side_effect=AIError("rate_limited")), pytest.raises(EvaluatorFailedError, match="rate_limited"):
        evaluate_fit(JD, RESUME)
