# Future

Known issues, and things to consider later.

1. **The crop editor overflows in narrow windows with the HTML pane open.** The image shrinks to the room left, but below about 790 px the text box (56 characters wide to start) and the image's four buttons don't fit side by side, so Apply and × are cut off at the dialog's right edge. Closing the pane, or dragging the text box narrower, gets out of it. A possible fix: let the text box start narrower in small windows (`#html-text { width: min(56ch, 40vw) }`).
2. **A press in an edge zone resizes or spans instead of moving the tile.**
3. **Export fails past Chrome's canvas height limit** (about 32,000 px).
4. **Photos added together can leave one alone**, full width, in the last row.
5. **Races that need odd timing are left alone.**
6. **A long-used tab can get slow**; a new tab is fine (browser memory).
7. **A very thin tile in the collage cuts off its ×** (under about 30 px tall: a thin banner). The × is 24 px, 6 px in from the top. In the tray each tile is the tray's height and at least half as wide, so it's always whole there.
8. **Save as could write over another kind of PhotoZero file.** Collages share the `.pz.json` extension with any later PhotoZero files, and only collages (`"schema": "pz-collage"`) are listed, so typing another file's name in Save as would replace it without asking. None exist yet; when one does, Save as should refuse a name taken by a file that isn't a collage.
