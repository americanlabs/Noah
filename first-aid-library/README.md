# What is in the first aid library

Noah's optional first aid feature answers medical questions from a small library of published first aid books, not from the model alone. This folder shows what that library holds, so you can see what you would get before you set it up. The books themselves are not in this repository, because most of them are under copyright.

- **5 books,** 1,486 pages in total.
- **4,804 passages** on the device. Each one is about 900 characters, or roughly 140 words.
- **4 passages** go to the model for each medical question.
- **English only.** Albanian questions are translated into English before the search.
- **Built on 27 August 2026.**

## The five books

| Book | Published | Pages used | Passages | Share | Rights |
|---|---|---|---:|---:|---|
| International First Aid, Resuscitation and Education Guidelines | IFRC, 2025 edition | 594 of 594 | 2,175 | 45% | © IFRC 2025 |
| Where There Is No Doctor, by David Werner | Hesperian Foundation, revised edition of 1992 (first edition 1977) | 512 of 512 | 1,433 | 30% | © Hesperian Foundation 1992 |
| FM 21-76 US Army Survival Manual | US Department of the Army, 1992, in an abridged text reprint | 208 of 233 | 692 | 14% | US government work, public domain |
| Are You Ready? A Guide to Citizen Preparedness | FEMA, early 2000s edition (the file dates from 2003 to 2005) | 108 of 108 | 377 | 8% | US government work, public domain |
| Psychological First Aid: Guide for Field Workers | WHO, War Trauma Foundation and World Vision International, 2011 | 64 of 64 | 125 | 3% | © WHO 2011, all rights reserved |

You can get the IFRC guidelines from ifrc.org, Where There Is No Doctor for free from hesperian.org, the FEMA guide from fema.gov, and the WHO guide from who.int. FM 21-76 is public domain and easy to find online.

The counts per book come from rebuilding the index offline from the same five files with the same code. That rebuild gives 4,802 passages against the 4,804 on the device, so a single count can be off by one or two.

### What each book brings

- **IFRC guidelines.** The newest and largest source, and the one the model is told to prefer when the books disagree. Current guidance on resuscitation, breathing problems, injuries, medical conditions, heat and cold, and mental distress, with notes on the evidence behind each recommendation.
- **Where There Is No Doctor.** A classic handbook for villages far from medical care. It covers everyday illness, infections, pregnancy and childbirth, children's health, and has a long section on medicines and their doses.
- **FM 21-76.** Wilderness survival: shelter, water, fire, food, plants and animals, and survival in desert, tropical, cold and sea conditions. Its medicine chapter is not in the device copy, as explained below.
- **Are You Ready?** Preparing for and getting through disasters: supplies, evacuation, floods, storms, heat, earthquakes, fires and chemical accidents. It is written for households in the United States.
- **Psychological First Aid.** How to support someone emotionally in the first hours and days after a crisis. It is about kind, practical support, not treatment.

## What Noah changes in the books

- **Two chapters of FM 21-76 are left out.** The device copy leaves out Chapter 4, Basic Survival Medicine (pages 16 to 37), and Chapter 10, Poisonous Plants (pages 109 to 111). Chapter 10 was removed on 27 August 2026 because it tells the reader to make a poisoned person vomit, which current guidance advises against. If you build the library from the same 233-page abridged copy, remove those two page ranges. In any other copy of the manual, remove the same two chapters.
- **Outdated instructions are filtered out while the index is built.** Outside the IFRC guidelines, passages that tell the reader to make someone vomit, or to loosen a tourniquet now and then, are dropped. On the device this removed 10 passages, 8 from Where There Is No Doctor and 2 from the FEMA guide. The filter in the current code keeps passages that only warn against those practices, so a fresh build comes out at 4,807.

## Topics

A passage counts toward a topic when it mentions it. One passage can mention several topics, so the column does not add up to the total. Front matter, indexes and reference lists are left out. These are keyword counts, so read them as a rough map rather than a clinical audit.

| Topic | Passages | Mostly from |
|---|---:|---|
| CPR and resuscitation | 622 | IFRC |
| Choking | 54 | IFRC |
| Breathing problems and asthma | 119 | IFRC, Where There Is No Doctor |
| Bleeding and wounds | 412 | IFRC, Where There Is No Doctor |
| Burns | 155 | IFRC, Where There Is No Doctor, FM 21-76 |
| Broken bones, sprains and dislocations | 98 | IFRC, Where There Is No Doctor |
| Head, neck and spine injuries | 91 | IFRC |
| Poisoning and overdose | 216 | IFRC, Where There Is No Doctor, FM 21-76 |
| Bites and stings | 198 | IFRC, Where There Is No Doctor, FM 21-76 |
| Allergic reactions | 141 | Where There Is No Doctor, IFRC |
| Heart attack and stroke | 262 | IFRC |
| Seizures | 92 | IFRC, Where There Is No Doctor |
| Diabetes and blood sugar | 65 | IFRC, Where There Is No Doctor |
| Shock, fainting and unconsciousness | 355 | IFRC, Where There Is No Doctor |
| Heat illness and dehydration | 185 | Where There Is No Doctor, IFRC |
| Cold injuries | 69 | IFRC, FM 21-76 |
| Drowning | 79 | IFRC |
| Pregnancy and childbirth | 369 | Where There Is No Doctor |
| Children and babies | 1,110 | Where There Is No Doctor, IFRC |
| Fever and infections | 888 | Where There Is No Doctor, IFRC |
| Medicines and doses | 543 | Where There Is No Doctor, IFRC |
| Emotional support and mental distress | 404 | IFRC, Psychological First Aid |
| Disasters and evacuation | 301 | Are You Ready?, IFRC |
| Survival skills: water, fire, shelter, food | 300 | FM 21-76, Are You Ready? |

## Coverage limits

- **English only.** Albanian questions are translated into English for the search, and the answer is translated back. A translation slip can change what the search finds.
- **Nothing specific to Albania.** No passage mentions Albania, and there are no local emergency numbers or services. The FEMA guide is written for the United States and tells readers to call 911.
- **Mostly older books.** Only the IFRC guidelines are current. The others date from 1992, the early 2000s and 2011. The model is told to prefer the IFRC guidelines when books disagree, and known outdated instructions are filtered out, but an older detail can still come through.
- **Text only.** The index keeps the text of each PDF and loses its drawings, tables and layout. Where There Is No Doctor teaches a lot through drawings, and in places its amounts come out in the wrong order. The rehydration drink in the samples shows this.
- **Cut by length.** Passages are cut at about 900 characters, so many start or stop in the middle of a sentence. Neighbouring passages overlap by 150 characters, so a sentence cut at one edge is usually whole in the next one.
- **Not every passage is advice.** About 650 passages, one in seven, are front matter, indexes, reference lists, vocabulary or addresses. The Army manual also repeats its page header, which sits inside 229 of its 692 passages.
- **Only four passages per question.** A procedure that runs over several pages may be only partly in view when the model answers.
- **Medicine doses are included.** Where There Is No Doctor has 240 passages on medicines and doses. The model is told never to invent a dose, and the safety layer adds a caution whenever an answer names a prescription medicine.
- **Not reviewed as a whole.** No medical professional has reviewed this library for Noah. It is a backup for when nothing better is available, not a medical device.

## Browse the library

- [contents.md](contents.md) lists every chapter of every book with the number of passages it gives.
- [samples.md](samples.md) shows nine real passages: four printed in full from the public domain books, and five described from the copyrighted ones.
- [docs/safety-system.md](../docs/safety-system.md) explains the safety rules that check every medical answer.
- Step 4 of [software/README.md](../software/README.md) explains how to build the library on your own device.
