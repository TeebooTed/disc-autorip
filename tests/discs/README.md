# Real discs, as test cases

Each `.json` file here is a disc report: what a disc's titles looked like to the title picker, saved with **Save disc
report** in the settings screen (or `autorip --disc-report`). `tests/test_disc_reports.py` runs every one through the
current title picker and checks it against `expected`.

To add one from a bug report:

1. Save the reporter's file here with a short name, like `big-hero-6.json`.
2. Fill in `expected`:
   - `kind` is `movie`, `tv`, or `films` for a disc with two or more different films (a double feature);
   - `titles` lists the right title numbers. For a movie, list every title that would be right, for example each
     language version of the same film; the test passes if the picked title is one of them. For TV, give the
     episodes in order; for `films`, every film's title number, in order.
3. Run `python3 -m unittest tests/test_disc_reports.py`. It fails until the picker is fixed, which is the point.
   Once it passes, every later change is checked against this disc too.

A report holds the disc's label and MakeMKV's name for it, and each title's length, size, chapters, playlist, segment
order, audio languages and picture size. It has no video, file paths or drive serial numbers. `picked` is what that
version chose. `picked` and `result` are only for reference; the test uses `expected`.

`lego-star-wars-padawan-menace.json` is Dale's report for a disc 1.1.0 skipped: a 22-minute special with extras.

`emperors-new-groove-double-feature.json` was rebuilt from a report's numbers for its two films; replace it with
the saved report.

`big-hero-6-synthetic.json` was made by hand from the v0.16 breakdown. It shows the format, and should be replaced by
a real report.
