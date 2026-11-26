# School Feedback Portal

A Streamlit + SQLite school feedback management application with separate student, teacher, and principal experiences.

## Features

### Student
- Monthly allocation of 100 feedback points.
- Unused points carry over; balance is capped at 200.
- Point costs: simple feedback 10, detailed feedback 20, formal complaint 35, administrative request 50, principal attention request 75, priority administrative escalation 100.
- Emergency / safeguarding reporting is free.
- Teacher ratings are free. One rating per teacher per student account for the lifetime of the account; students can edit their existing rating. Reviewer names are hidden in the student-facing teacher review section.
- View own submissions and point transaction history.

### Teacher
- Send private messages to administration about salary, staff ID/account access, workload, facilities and other concerns.
- View own submitted messages.

### Principal / Administration
- Feedback inbox with category, status and priority filters.
- Emergency submissions are ordered first.
- Update submission status.
- View teacher rating averages and written ratings.
- Create student and teacher accounts.
- Export feedback as CSV.

## Run locally

1. Install Python 3.10 or newer.
2. Open a terminal in this folder.
3. Create and activate a virtual environment (recommended).
4. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

5. Start the app:

   ```bash
   streamlit run app.py
   ```

## Initial principal login

- Username: `principal`
- Password: `ChangeMe123!`

**Immediately change the initial password after first login.** The application creates `school_feedback.db` in the project directory on first run.

## Deploy on Streamlit Community Cloud

1. Upload `app.py`, `requirements.txt`, and this README to a GitHub repository.
2. Create a Streamlit Community Cloud app using `app.py` as the main file.
3. Deploy.
4. Sign in with the initial principal login and change the password.
5. Create individual student and teacher accounts from the principal dashboard.

## Important deployment and safety notes

- SQLite is suitable for a small prototype or a single persistent server instance. Before a real school-wide production launch, use managed PostgreSQL or another durable database, configure backups, HTTPS, access controls, monitoring and a tested recovery plan.
- Streamlit Community Cloud storage may not be suitable as the sole permanent database store. Confirm the hosting platform's persistence guarantees before entering real student data.
- Do not treat the free emergency reporting channel as a replacement for calling local emergency services or contacting a trusted adult/school safeguarding officer. A real school must assign staff to monitor and respond to alerts.
- Teacher ratings and written comments are visible to signed-in students in this starter version. Before real deployment, establish moderation, anti-retaliation, privacy, retention and appeal policies. Consider showing only aggregated/anonymized feedback to students.
- This starter version does not include email/SMS alerts, file attachments, real-time chat, password reset, account deactivation UI, or advanced audit logs.
- Do not use real student personal information during testing.
