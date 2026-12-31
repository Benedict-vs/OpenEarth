const DATASET = "https://huggingface.co/datasets/UNEP-IMEO/MARS-S2L";
const LICENCE = "https://creativecommons.org/licenses/by-nc-sa/4.0/";

/** Name, source and licence, as CC-BY-NC-SA asks for wherever UNEP's data is shown. */
export function UnepAttribution() {
  return (
    <>
      UNEP IMEO,{" "}
      <a href={DATASET} target="_blank" rel="noreferrer">
        MARS-S2L dataset
      </a>
      ,{" "}
      <a href={LICENCE} target="_blank" rel="noreferrer">
        CC-BY-NC-SA 4.0
      </a>
    </>
  );
}
