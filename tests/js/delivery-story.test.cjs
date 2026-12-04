const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../app/official_site/story.js'), 'utf8');
const story = import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);

test('uneven chapter spacing scrubs in either direction and clamps at both ends', async () => {
  const { chapterPosition } = await story;
  const stops = [225, 625, 1225];
  for (const [readingPoint, expected] of [[-10, 0], [225, 0], [425, .5], [625, 1],
    [925, 1.5], [1225, 2], [1800, 2], [775, 1.25], [325, .25]]) {
    assert.equal(chapterPosition(stops, readingPoint), expected);
  }
});
