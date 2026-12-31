"""Print real examples of every terminal style and log format.

Run it in a terminal to see the boxes, colors and progress bar. Redirect standard error to a
file to see what a pipe or a file gets::

    uv run scripts/demo_output.py
    uv run scripts/demo_output.py 2> demo.txt
"""

from __future__ import annotations

import argparse
import sys
import time

from python_repo_template.style import Output, Palette, Role, Rows, Span, separated

STEPS = 40
"""Items in each progress bar stage."""


def section(out: Output, title: str, detail: str = "") -> None:
    """Print a section's heading, after an empty line.

    Args:
        out: Where to print.
        title: What the section shows.
        detail: A short description, or ``""``.
    """
    print(file=sys.stderr)
    out.headline(title, detail)


def show_styles(out: Output, delay: float) -> None:
    """Print each role, and each kind of output ``style.py`` has.

    Args:
        out: Where to print.
        delay: Seconds between progress bar steps.
    """
    palette = Palette()
    section(out, "Roles", "each role in its color from the default palette")
    for role in Role:
        out.line(Span(f"{role.name}: {palette.color(role)}", role))

    section(out, "line", "spans with different roles on one line")
    out.line(("Updated ", Span("requests", Role.ACCENT), " to ", Span("2.33.0", Role.GOOD)))

    section(out, "panel", "one for each role, then one with a table")
    for role in Role:
        out.panel(f"{role.name} panel", ["Ordinary text.", Span("Text with the role.", role)], role)
    table = Rows(
        (
            (Span("contoso", Role.ACCENT), "token expired", Span("renew it", Role.ATTENTION)),
            (Span("fabrikam", Role.ACCENT), "no license", Span("assign one", Role.ATTENTION)),
        )
    )
    body = separated([[table], [Span("A second group, after an empty line.", Role.DIM)]])
    out.panel("Needs attention: 2", body, Role.ATTENTION)

    section(out, "progress", "a stage with no total, then one with a total")
    with out.progress() as bar:
        for label, total in (("Looking for tenants", None), ("Checking tenants", STEPS)):
            bar.stage(label, total)
            for _ in range(STEPS):
                time.sleep(delay)
                bar.advance()

    section(out, "status", "the last line of a command")
    out.status("CLEAN", "nothing to do", Role.GOOD)
    out.status("CHANGED", "review the changes, then commit", Role.ATTENTION)
    out.status("FAILED", "renew the token, then run again", Role.BAD)


def show_plain_form() -> None:
    """Print a panel and a status as a pipe or a file gets them."""
    out = Output(sys.stderr, terminal=False)
    section(out, "Plain form", "what a pipe or a file gets")
    out.panel("Needs attention: 1", [Rows((("contoso", "token expired"),))], Role.ATTENTION)
    out.status("FAILED", "renew the token, then run again", Role.BAD)


# <template-only feature="logging">
def show_logging(out: Output, delay: float) -> None:
    """Print each log format, a log line during a progress bar, and the end-of-run lines.

    It sets up logging anew for each one, and removes its handlers at the end.

    Args:
        out: Where to print the headings.
        delay: Seconds between progress bar steps.
    """
    # Imported here, so the file also lints in a project without logging.
    import logging

    from python_repo_template import log

    def log_each_level() -> None:
        """Log one message at each level, a long message and a traceback."""
        logger.debug("Read 3 tenants from the config file")
        logger.info("Checked 3 tenants")
        logger.warning("Token for contoso expires in 2 days")
        logger.error("Could not reach fabrikam")
        logger.critical("No tenant could be checked")
        logger.warning(
            "Token for tailspin expires in 2 days. Renew it before the next run, or the run "
            "skips this tenant and reports it as failed."
        )
        try:
            raise ValueError("expiry date is not a date")
        except ValueError:
            logger.exception("Could not read the token")

    logger = logging.getLogger(f"{log.PACKAGE}.demo")
    custom = "%(levelname)s [%(name)s] %(message)s"
    for spec in (*log.FORMAT_ALIASES, custom):
        note = "the log file's default, which has no color there" if spec == "full" else ""
        section(out, f"Log format: {spec}", note)
        terminal = log.TerminalOutput(level=logging.DEBUG, format=spec)
        log.configure_logging(terminal=terminal, file=None)
        log_each_level()

    section(out, "Log lines during a progress bar")
    log.configure_logging(file=None)
    with out.progress() as bar:
        bar.stage("Checking tenants", STEPS)
        for step in range(STEPS):
            if step % 10 == 5:
                logger.warning("Slow answer for tenant %d", step)
            time.sleep(delay)
            bar.advance()

    section(out, "End of run", "problems are printed again when the program ends")
    log.configure_logging(terminal=None, file=None, end_of_run=log.EndOfRunOutput())
    logger.warning("Token for contoso expires in 2 days")
    logger.error("Could not reach fabrikam")
    log.print_end_of_run()
    log.remove_managed_handlers()


# </template-only>
def main(argv: list[str] | None = None) -> int:
    """Print the examples on standard error.

    Args:
        argv: The arguments, or None for the command line's.

    Returns:
        The exit code, 0.
    """
    parser = argparse.ArgumentParser(
        description="Print real examples of every terminal style and log format."
    )
    parser.add_argument(
        "--delay", type=float, default=0.05, help="Seconds between progress bar steps."
    )
    args = parser.parse_args(argv)

    out = Output(sys.stderr)
    show_styles(out, args.delay)
    show_plain_form()
    # <template-only feature="logging">
    show_logging(out, args.delay)
    # </template-only>
    return 0


if __name__ == "__main__":
    sys.exit(main())
