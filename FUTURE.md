# Future

Known issues, and things to consider later.

1. **The crop editor overflows in narrow windows with the HTML pane open.** Below about 830 px, the text box (56 characters wide to start) and the image's four buttons don't fit side by side, so the dialog runs about 30 px past the window and Done is partly cut off. Closing the pane, or dragging the text box narrower, gets out of it. A possible fix: let the text box start narrower in small windows (`#markup { width: min(56ch, 40vw) }`).
2. **A press in an edge zone resizes or spans instead of moving the photo.**
3. **Export fails past Chrome's canvas height limit** (about 32,000 px).
4. **Photos added together can leave one alone**, full width, in the last row.
5. **The help popover is cut off in short windows.**
6. **Races that need odd timing are left alone.**
7. **A long-used tab can get slow**; a new tab is fine (browser memory).
