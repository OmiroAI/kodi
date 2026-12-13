'use strict';
// Raw HTML stays text; markdown-it rejects unsafe link schemes by default.
const descriptionMarkdown = window.markdownit({ html: false, linkify: false });
// Descriptions must not initiate remote image requests.
descriptionMarkdown.disable('image');
function renderDescription(value) {
  return descriptionMarkdown.render(String(value ?? ''));
}
