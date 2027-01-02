/** A place's name inside a sentence: "the District of Columbia", or "the Town of Abrams" for "Town of Abrams - Oconto County". */
export const withArticle = (name: string): string =>
  /^(District|City|Town|Township|Village) of /.test(name) ? `the ${name.replace(/ - .* County$/, '')}` : name;
