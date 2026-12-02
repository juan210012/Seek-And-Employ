from datetime import date

from seek_and_employ.text import html_to_text, mentions_remote, parse_deadline, parse_salary


def test_html_to_text_keeps_structure():
    html = "<div><p>Intro</p><ul><li>One</li><li>Two</li></ul><p>A&amp;B</p></div>"
    text = html_to_text(html)
    assert "Intro" in text and "• One" in text and "• Two" in text and "A&B" in text
    assert text.index("One") < text.index("Two")


def test_parse_deadline_workday_format():
    text = "Application Deadline:\n10/19/2026\nAddress: 33 Dundas Street West"
    assert parse_deadline(text) == date(2026, 10, 19)


def test_parse_deadline_written_month_and_iso():
    assert parse_deadline("Applications close on October 24, 2026.") == date(2026, 10, 24)
    assert parse_deadline("Closing date: 2026-11-02") == date(2026, 11, 2)
    assert parse_deadline("Apply by Sept. 5 2026") == date(2026, 9, 5)


def test_parse_deadline_absent():
    assert parse_deadline("We review applications on a rolling basis.") is None


def test_parse_posted_date():
    from seek_and_employ.text import parse_posted_date
    assert parse_posted_date("Posting Date: November 27, 2026\nClosing Date: Dec 25, 2026") == date(2026, 11, 27)
    assert parse_posted_date("Date posted: 2026-11-30") == date(2026, 11, 30)
    assert parse_posted_date("Posted on 11/20/2026") == date(2026, 11, 20)
    assert parse_posted_date("No posting date mentioned here") is None


def test_parse_salary():
    text = "Salary: $70,000.00 - $150,000.00 Pay Type: Salaried"
    assert parse_salary(text) == "$70,000.00 - $150,000.00"
    assert parse_salary("No pay info") is None


def test_mentions_remote():
    assert mentions_remote("This role is fully remote within Canada")
    assert mentions_remote("Work from home 3 days")
    assert not mentions_remote("This is a hybrid role in Toronto")
    assert not mentions_remote("Remotely related")  # word boundary


def test_virtual_benefits_are_not_remote_work():
    assert not mentions_remote("Telemedicine service * Virtual sleep clinic")
    assert mentions_remote("This is a virtual role open across Canada")
    assert mentions_remote("Full-time telework")
    assert not mentions_remote("Reimbursement of telework equipment")


def test_french_detection():
    from seek_and_employ.text import french_required_by_text, mostly_french
    fr = ("Nous recherchons un chargé de projets pour notre équipe. Le poste exige de "
          "l'expérience en gestion de projets et une connaissance des systèmes. Vous serez "
          "responsable de la planification et du suivi des projets avec les clients et la direction. ") * 2
    assert mostly_french(fr)
    assert not mostly_french("We are looking for a project manager for the team with experience in delivery. " * 3)
    assert french_required_by_text("PM", "Bilingualism (French and English) is required for this role.")
    assert french_required_by_text("PM", "Proficiency in French is mandatory.")
    assert not french_required_by_text("PM", "Bilingual (English/Spanish) required.")
    assert not french_required_by_text("PM", "Bilingualism (English and French) would be an asset.")
    assert not french_required_by_text("PM", "English is required; French is an asset.")
    assert not french_required_by_text("PM", "English, French and Spanish an asset, but not mandatory")
    assert french_required_by_text("PM", "For candidates located in Quebec, bilingualism is required.")
    assert french_required_by_text("PM", "You can work effectively in both English and French daily.")
    assert not french_required_by_text("PM", "Bilingualism is required (English and Spanish).")
    assert french_required_by_text("PM", "Official language requirement: Bilingual - imperative")
    assert not french_required_by_text("PM", "Official language requirement: Bilingual - non-imperative")
    assert not french_required_by_text("PM", "Official language requirement: English essential")
