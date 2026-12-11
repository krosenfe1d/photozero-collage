# Future

Things to consider later.

1. **The crop editor overflows in narrow windows with the HTML pane open.** Below about 830 px, the text box (56 characters wide to start) and the image's four buttons don't fit side by side, so the dialog runs about 30 px past the window and Done is partly cut off. Closing the pane, or dragging the text box narrower, gets out of it. A possible fix: let the text box start narrower in small windows (`#markup { width: min(56ch, 40vw) }`).
