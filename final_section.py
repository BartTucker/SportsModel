"""Add a Final section to generated sport boards.

The section reads the latest graded pick log in the browser, because grading
runs after the board generators in each update.
"""


def final_section_html(league):
    return (
        '<section id="finalPicks" data-league="' + league + '" aria-live="polite" hidden>'
        + '<noscript><a href="../record.html">View final results</a></noscript></section>'
        + chr(10) + '  <script src="../board-finals.js"></script>'
        # Live plays in progress (board-live.js inserts its section before Final).
        + chr(10) + '  <script src="../board-live.js"></script>' + chr(10)
    )
