# Future

Known issues, and things to consider later.

1. **Export fails if the collage is extremely tall**, and Chrome can't open a very tall JPEG even when it exports.
2. **Photos added together can leave one alone**, full width, in the last row.
3. **Races that need odd timing are left alone.**
4. **A long-used tab can get slow**; a new tab is fine (browser memory).
5. **A very thin tile in the collage cuts off its ×** (under about 30 px tall: a thin banner). The × is 24 px, and there a quarter of the way down. In the tray each tile is the tray's height and at least half as wide, so it's always whole there.
6. **Opening a collage of big photos takes a moment.** Most of it is decoding the files, which can't be skipped. Ways to cut it: show tiles from the decoded image directly, not through a JPEG copy (about a third of the time, but every photo's pixels held: much more memory); keep screen copies between sessions, so a collage opens fast the second time; show the layout first and fill in the images as they're ready (feels faster, isn't).
7. **Leaving full screen sometimes sends the window to the Dock** (Edge on a Mac). The cause isn't known: nothing in the app minimizes a window, and waiting between presses of F makes no difference. Not tried in Chrome. If it gets in the way, F could fill the browser window instead, with the tabs and address bar left showing.
8. **In full screen, the pointer can stay an arrow on a tile** after touching the left edge of the screen (Edge on a Mac), until the next tile or key press. Only its look is wrong. Making the app ask for the hand again as the pointer comes back from the edge didn't help.
9. **To try on a trackpad: a sideways swipe shouldn't go back a page.** Swipe past either end of the tray, over the collage and over the sidebar. One line of CSS (`overscroll-behavior-x: contain`) is meant to stop it, but reports differ on whether it does, and it hasn't been tried with a real trackpad.
10. **To try on Windows: iPhone photos (HEIC).** They have only been tried on a Mac. Edge on Windows may also need Microsoft's HEVC Video Extension; without a decoder, the first screen should say to convert them.
11. **To look at on Windows: the collage intro.** It has only been seen on a Mac. Its line breaks were checked with a stand-in for the Windows font, and the emoji are drawn differently there.
12. **To look at on Windows: text typed on an image.** Its line breaks and the popup above it have only been seen on a Mac.
13. **An edited photo can go back to its original.** If a photo is edited while its collage is closed, and a copy of the original is in the folder too, the collage opens with the original: it's the one with the length saved. With the collage open, ↻ and then Save keeps the edited one.
14. **Hidden photos that were moved or renamed show again.** Only the photos in the collage and tray have their length saved, to be found again by.
15. **A tilted text near a photo's right edge can run out of view while it's written in**, as it's written upright. It's in its place again once done.
16. **Several photos dropped as new rows could match the row above**: as many in a row, so as large, for a page of photos all alike.
17. **The note for a missing photo can't be given a tile shape.** The photo keeps the one it had, and can be given another once it's found again.
18. **With all photos in one tile shape, Shuffle does nothing if no two tiles are the same size**, and isn't grayed. Nor does it with every tile in one group.
19. **With a group in the collage, Shuffle only comes near the target height.** Fit does the rest: done by Shuffle, it would trim the group a little more each time.
20. **In an intricate collage full of spacers, a drop or a drag of a whole divider can very rarely go wrong**: the drop does nothing, or the tiles don't quite fill the collage. Seen only in tests with random changes; undo puts it right.
21. **What a tile shows can shift very slightly** when its collage is saved and opened again, seldom by enough to see. Probably the rounding in the file; not looked into.
22. **A missing photo's note loses its own zoom** when the collage is opened again, as the note is made afresh. The photo's own is kept.
23. **The hints in the toolbar cover Zoom in a narrower window**, while they show, as there's no room beside it. In full screen there are none, as there's no toolbar.
24. **To look at on Windows: the hints.** The names of its keys are longer, and they have only been seen on a Mac.
25. **The collage intro needs a rewrite.** Its steps are from before edges, drops and groups worked as they do now, and step 8, "Stretch me", doesn't work as it says: no blue frame appears.
