#!/usr/bin/env python3
"""Library Management System - Flask website (same SQLite database as app.py).

Run:  python3 web.py          then open http://127.0.0.1:5000
      python3 web.py --reset  rebuild the database from schema.sql + seed.sql
"""
import sqlite3
import sys
from datetime import date, timedelta

from flask import Flask, flash, g, redirect, render_template, request, url_for

from app import LOAN_DAYS, connect, init_db

app = Flask(__name__)
app.secret_key = "library-capstone-demo"  # needed for flash messages


# ---------------------- DB connection per request ----------------------
def db():
    if "conn" not in g:
        g.conn = connect()  # row_factory + PRAGMA foreign_keys come from app.connect()
    return g.conn


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def q(sql, params=()):
    return db().execute(sql, params).fetchall()


# ------------------------------ Dashboard ------------------------------
@app.route("/")
def dashboard():
    stats = {
        "titles": q("SELECT COUNT(*) FROM books")[0][0],
        "copies_out": q("SELECT COUNT(*) FROM loans WHERE return_date IS NULL")[0][0],
        "members": q("SELECT COUNT(*) FROM members")[0][0],
        "overdue": q("SELECT COUNT(*) FROM v_overdue")[0][0],
        "unpaid": q("SELECT COALESCE(SUM(amount),0) FROM fines WHERE paid=0")[0][0],
    }
    recent = q("SELECT l.loan_id, m.name AS member, b.title, l.issue_date, l.due_date, l.return_date "
               "FROM loans l JOIN members m USING(member_id) JOIN books b USING(book_id) "
               "ORDER BY l.loan_id DESC LIMIT 5")
    return render_template("dashboard.html", stats=stats, recent=recent)


# -------------------------------- Books --------------------------------
@app.route("/books")
def books():
    term = request.args.get("q", "").strip()
    like = f"%{term}%"
    rows = q("SELECT book_id, isbn, title, authors, category, available_copies, total_copies "
             "FROM v_book_availability WHERE title LIKE ? OR authors LIKE ? OR category LIKE ? "
             "ORDER BY title", (like, like, like))
    return render_template("books.html", books=rows, term=term)


@app.route("/books/add", methods=["GET", "POST"])
def add_book():
    if request.method == "POST":
        f = request.form
        authors = [a.strip() for a in f["authors"].split(",") if a.strip()]
        try:
            conn = db()
            with conn:  # one transaction: all inserts succeed or none do
                conn.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (f["category"].strip(),))
                cid = conn.execute("SELECT category_id FROM categories WHERE name=?",
                                   (f["category"].strip(),)).fetchone()[0]
                copies = int(f["copies"])
                cur = conn.execute(
                    "INSERT INTO books(isbn,title,category_id,published_year,total_copies,available_copies) "
                    "VALUES (?,?,?,?,?,?)",
                    (f["isbn"].strip(), f["title"].strip(), cid, int(f["year"]), copies, copies))
                for a in authors:
                    conn.execute("INSERT OR IGNORE INTO authors(name) VALUES (?)", (a,))
                    aid = conn.execute("SELECT author_id FROM authors WHERE name=?", (a,)).fetchone()[0]
                    conn.execute("INSERT INTO book_authors VALUES (?,?)", (cur.lastrowid, aid))
            flash(f"Book '{f['title']}' added.", "ok")
            return redirect(url_for("books"))
        except (sqlite3.Error, ValueError) as e:
            flash(f"Could not add book: {e}", "err")
    return render_template("add_book.html")


# ------------------------------- Members -------------------------------
@app.route("/members")
def members():
    rows = q("SELECT m.member_id, m.name, m.email, m.phone, m.joined_on, m.status, "
             "COUNT(l.loan_id) AS books_out FROM members m "
             "LEFT JOIN loans l ON l.member_id=m.member_id AND l.return_date IS NULL "
             "GROUP BY m.member_id ORDER BY m.name")
    return render_template("members.html", members=rows)


@app.route("/members/add", methods=["GET", "POST"])
def add_member():
    if request.method == "POST":
        f = request.form
        try:
            with db() as conn:
                conn.execute("INSERT INTO members(name,email,phone) VALUES (?,?,?)",
                             (f["name"].strip(), f["email"].strip(), f["phone"].strip() or None))
            flash(f"Member '{f['name']}' added.", "ok")
            return redirect(url_for("members"))
        except sqlite3.Error as e:
            flash(f"Could not add member: {e}", "err")
    return render_template("add_member.html")


@app.route("/members/<int:mid>/delete", methods=["POST"])
def delete_member(mid):
    conn = db()
    try:
        with conn:
            cur = conn.execute("DELETE FROM members WHERE member_id=?", (mid,))
        flash("Member deleted." if cur.rowcount else "Member not found.", "ok" if cur.rowcount else "err")
    except sqlite3.IntegrityError:
        with conn:
            conn.execute("UPDATE members SET status='SUSPENDED' WHERE member_id=?", (mid,))
        flash("Member has loan history, so the foreign key blocked deletion. Member was suspended instead.", "err")
    return redirect(url_for("members"))


@app.route("/members/<int:mid>/activate", methods=["POST"])
def activate_member(mid):
    with db() as conn:
        conn.execute("UPDATE members SET status='ACTIVE' WHERE member_id=?", (mid,))
    flash("Member re-activated.", "ok")
    return redirect(url_for("members"))


# --------------------------- Issue / Return ---------------------------
@app.route("/issue", methods=["GET", "POST"])
def issue():
    if request.method == "POST":
        issue_day = date.today()
        due = issue_day + timedelta(days=LOAN_DAYS)
        try:
            with db() as conn:  # triggers enforce stock, suspension and 3-book limit
                conn.execute("INSERT INTO loans(book_id,member_id,issue_date,due_date) VALUES (?,?,?,?)",
                             (int(request.form["book_id"]), int(request.form["member_id"]),
                              issue_day.isoformat(), due.isoformat()))
            flash(f"Book issued. Due on {due}.", "ok")
            return redirect(url_for("issue"))
        except (sqlite3.Error, ValueError) as e:
            flash(f"Cannot issue: {e}", "err")
    books_ = q("SELECT book_id, title, available_copies FROM books ORDER BY title")
    members_ = q("SELECT member_id, name, status FROM members ORDER BY name")
    return render_template("issue.html", books=books_, members=members_)


@app.route("/return", methods=["GET", "POST"])
def return_book():
    if request.method == "POST":
        lid = int(request.form["loan_id"])
        with db() as conn:
            cur = conn.execute("UPDATE loans SET return_date=? WHERE loan_id=? AND return_date IS NULL",
                               (date.today().isoformat(), lid))
        if cur.rowcount == 0:
            flash("No open loan with that id.", "err")
        else:
            fine = q("SELECT amount FROM fines WHERE loan_id=?", (lid,))
            flash(f"Returned late. Fine charged: Rs {fine[0][0]:.2f}" if fine else "Returned on time. No fine.",
                  "err" if fine else "ok")
        return redirect(url_for("return_book"))
    rows = q("SELECT l.loan_id, m.name AS member, b.title, l.issue_date, l.due_date, "
             "l.due_date < date('now') AS late FROM loans l "
             "JOIN members m USING(member_id) JOIN books b USING(book_id) "
             "WHERE l.return_date IS NULL ORDER BY l.due_date")
    return render_template("return.html", loans=rows)


# ------------------------------- Reports -------------------------------
@app.route("/overdue")
def overdue():
    return render_template("overdue.html", rows=q("SELECT * FROM v_overdue ORDER BY days_overdue DESC"))


@app.route("/fines")
def fines():
    rows = q("SELECT f.fine_id, m.name AS member, b.title, f.amount, f.paid FROM fines f "
             "JOIN loans l USING(loan_id) JOIN members m USING(member_id) JOIN books b USING(book_id) "
             "ORDER BY f.paid, f.fine_id")
    summary = q("SELECT m.name, SUM(f.amount) AS total, "
                "SUM(CASE WHEN f.paid=0 THEN f.amount ELSE 0 END) AS unpaid FROM fines f "
                "JOIN loans l USING(loan_id) JOIN members m USING(member_id) GROUP BY m.member_id")
    return render_template("fines.html", fines=rows, summary=summary)


@app.route("/fines/<int:fid>/pay", methods=["POST"])
def pay_fine(fid):
    with db() as conn:
        conn.execute("UPDATE fines SET paid=1 WHERE fine_id=?", (fid,))
    flash("Fine marked as paid.", "ok")
    return redirect(url_for("fines"))


@app.route("/reports")
def reports():
    popular = q("SELECT b.title, COUNT(*) AS times_issued FROM loans l JOIN books b USING(book_id) "
                "GROUP BY b.book_id ORDER BY times_issued DESC LIMIT 5")
    stock = q("SELECT c.name, SUM(b.total_copies) AS total, SUM(b.available_copies) AS available "
              "FROM books b JOIN categories c USING(category_id) GROUP BY c.category_id")
    top = q("SELECT m.name, COUNT(*) AS loans_taken FROM loans l JOIN members m USING(member_id) "
            "GROUP BY m.member_id ORDER BY loans_taken DESC")
    never = q("SELECT title FROM books WHERE book_id NOT IN (SELECT book_id FROM loans)")
    return render_template("reports.html", popular=popular, stock=stock, top=top, never=never)


if __name__ == "__main__":
    init_db(reset="--reset" in sys.argv)
    app.run(debug=True)
