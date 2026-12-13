'use strict'

// Antora sets "Edit this page" URLs (src.editUrl) only for files it reads itself.
// Files imported by @antora/collector-extension (the specification sources in
// specification_document/asciidoc/) get none, so build theirs from the content
// source's edit_url, using the file's path in the repository (src.scanned)
// instead of its path under the start_path. Register after the collector.
module.exports.register = function () {
  this.on('contentAggregated', ({ contentAggregate }) => {
    for (const { files } of contentAggregate) {
      for (const { src } of files) {
        const { scanned, origin, editUrl } = src
        if (!scanned || editUrl || !origin?.editUrlPattern) continue
        const pattern = origin.startPath
          ? origin.editUrlPattern.replace(`${origin.startPath}/%s`, '%s')
          : origin.editUrlPattern
        src.editUrl = pattern.replace('%s', scanned).replace(/ /g, '%20')
      }
    }
  })
}
