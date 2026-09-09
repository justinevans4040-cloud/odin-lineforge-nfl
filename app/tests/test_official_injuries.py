from odin_nfl.sources.official_injuries import parse_nfl_injury_report


HTML = """
<section class="nfl-o-injury-report__unit">
  <span class="nfl-c-matchup-strip__team-abbreviation"> NE </span>
  <span class="nfl-c-matchup-strip__team-abbreviation"> SEA </span>
  <div class="d3-o-section-sub-title"><span>Patriots</span></div>
  <table class="d3-o-reports--detailed"><tbody>
    <tr><td><a>Ben Brown</a></td><td>C</td><td>Knee</td>
    <td>Did Not Participate In Practice</td><td>Out</td></tr>
  </tbody></table>
  <div class="d3-o-section-sub-title"><span>Seahawks</span></div>
  <table class="d3-o-reports--detailed"><tbody>
    <tr><td><a>Ty Okada</a></td><td>S</td><td>Hamstring</td>
    <td>Limited Participation in Practice</td><td></td></tr>
  </tbody></table>
</section>
"""


def test_official_report_parser_assigns_rows_to_matchup_teams():
    parsed = parse_nfl_injury_report(HTML)

    assert parsed["report_teams"] == ["NE", "SEA"]
    assert parsed["rows"] == [
        {
            "team": "NE",
            "player_name": "Ben Brown",
            "position": "C",
            "report_primary_injury": "Knee",
            "practice_status": "Did Not Participate In Practice",
            "report_status": "Out",
        },
        {
            "team": "SEA",
            "player_name": "Ty Okada",
            "position": "S",
            "report_primary_injury": "Hamstring",
            "practice_status": "Limited Participation in Practice",
            "report_status": "",
        },
    ]


def test_official_report_parser_keeps_no_injuries_team_coverage():
    html = """
    <section class="nfl-o-injury-report__unit">
      <span class="nfl-c-matchup-strip__team-abbreviation"> SF </span>
      <span class="nfl-c-matchup-strip__team-abbreviation"> LAR </span>
      <div class="d3-o-section-sub-title"><span>49ers</span></div>
      <div>No Injuries Reported</div>
      <div class="d3-o-section-sub-title"><span>Rams</span></div>
      <div>No Injuries Reported</div>
    </section>
    """

    parsed = parse_nfl_injury_report(html)

    assert parsed["report_teams"] == ["SF", "LAR"]
    assert parsed["rows"] == []
