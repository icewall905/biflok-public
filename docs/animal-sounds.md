# Historical Google Home sound prompts

This checklist tracks the 113 distinct subjects named in the published
[Tech With Brett Google Home demonstration](https://techwithbrett.com/100-animal-sounds-with-google-home/)
and its [time-stamped video](https://www.youtube.com/watch?v=iQNhYJOxELI) from 2017.
It describes observed Google Home behavior at the time. The
[Google Conversational Actions sample library](https://developers.google.com/assistant/tools/sound-library/animals)
is a separate developer asset catalog. Google has not published an exhaustive
historical inventory of built-in speaker sound prompts that we could verify.

## Listen and replace recordings

Open **Media → Animal sounds** in Biflok. Signed-in users can search the catalog and play
clips in their browser. Administrators can replace a clip with a valid MP3 up to 5 MB or
select **Restore original**. The replacement is stored in PostgreSQL and used by Biflok
when a speaker requests that clip.

![Biflok Media page with audio controls and an administrator’s replacement actions](screenshots/animal-sounds.png)

Try “Bear sound” when a legacy Home Assistant sentence automation intercepts full animal
questions. A legacy automation may still play from its own audio directory. Its recordings
are separate from the Biflok catalog.

## Animal prompts from the demonstration

Biflok answers **112 of 113** of these subjects as of 13 December 2026, from a
catalog of 280 clips. A broader name may select a representative species, marked
in the table, such as a peregrine for "falcon", a bear for "panda" or a tortoise
for "turtle". "Dinosaur", "human", "butterfly", "dodo" and "chupacabra" select
original playful clips: butterflies are silent, dodos are extinct and no
recording for the folklore chupacabra exists to license. Individual
[recording credits](../web/public/assets/animal-sounds/credits.json) identify the
exact recording and license. No Google sound files are bundled.

| Spoken subject | Biflok clip |
| --- | --- |
| african gray parrot | african grey parrot |
| alligator | alligator |
| alpaca | alpaca |
| american robin | robin |
| anteater | anteater |
| antelope | antelope |
| ape | chimpanzee (representative) |
| baboon | baboon |
| badger | badger |
| bald eagle | eagle |
| bat | bat |
| bear | bear |
| beaver | beaver |
| bee | bee |
| beetle | beetle |
| bird | songbird (representative) |
| bottlenose dolphin | bottlenose dolphin |
| buffalo | bison (representative) |
| bullfrog | bullfrog |
| butterfly | butterfly |
| camel | camel |
| canadian goose | goose |
| cat | cat |
| cheetah | cheetah |
| chicken | chicken |
| chimpanzee | chimpanzee |
| chipmunk | chipmunk |
| cockatiel | cockatiel |
| cow | cow |
| coyote | coyote |
| crane | crane |
| cricket | cricket |
| crocodile | crocodile |
| deer | deer |
| dingo | dingo |
| dinosaur | dinosaur |
| dog | dog |
| dolphin | dolphin |
| donkey | donkey |
| dragonfly | dragonfly |
| duck | duck |
| eagle | eagle |
| elephant | elephant |
| elk | elk |
| falcon | peregrine falcon (representative) |
| flamingo | flamingo |
| fly | fly |
| fox | fox |
| frog | frog |
| gibbon | monkey (representative) |
| giraffe | giraffe |
| goat | goat |
| goose | goose |
| gorilla | gorilla |
| grasshopper | grasshopper |
| guinea pig | guinea pig |
| hedgehog | hedgehog |
| horse | horse |
| human | human |
| hummingbird | hummingbird |
| humpback whale | whale |
| hyena | hyena |
| killer whale | orca (representative) |
| lemur | lemur |
| leopard | leopard |
| lion | lion |
| llama | llama |
| manatee | — |
| monkey | monkey |
| moose | moose |
| mosquito | mosquito |
| mouse | mouse |
| orangutan | orangutan |
| ostrich | ostrich |
| otter | otter |
| owl | owl |
| panda | bear (representative) |
| panther | jaguar (representative) |
| parakeet | budgerigar (representative) |
| parrot | parrot |
| peacock | peacock |
| penguin | penguin |
| pig | pig |
| rabbit | rabbit |
| raccoon | raccoon |
| ram | sheep |
| rat | rat |
| rattlesnake | snake (representative) |
| rhino | rhino |
| robin | robin |
| roe deer | deer |
| rooster | rooster |
| sea lion | sea lion |
| seagull | seagull |
| seal | seal |
| sheep | sheep |
| sparrow | sparrow |
| squirrel | squirrel |
| swan | swan |
| tiger | tiger |
| toad | toad |
| tortoise | tortoise |
| turkey | turkey |
| turtle | tortoise (representative) |
| vulture | vulture |
| walrus | walrus |
| warthog | warthog |
| weasel | otter (representative) |
| whale | whale |
| wolf | wolf |
| wolverine | otter (representative) |
| woodpecker | woodpecker |
| zebra | zebra |

### Still missing (1)

**manatee.** No recording Biflok can ship was available. iNaturalist and
Wikimedia Commons hold no manatee audio under a free license, and the NOAA ocean
mammal library does not cover the species. The only recording we found is a 1955
commercial LP held at the Internet Archive, whose rights are unclear, so it is not
bundled.

## Other clips in the catalog

The other 180 clips fill out the soundboard beyond the demonstration's subjects:
91 recorded and 89 synthesized.

- **Land and freshwater wildlife (69)** — songbirds, owls, gulls, waders and
  gamebirds from the U.S. National Park Service, the U.S. Fish and Wildlife
  Service, the British Library and iNaturalist, plus primates (howler, vervet,
  squirrel monkey, tarsier, macaque, siamang), capybara, prairie dog, porcupine,
  jackal, wildebeest, sea otter, hippo, koala, kookaburra, bobcat, mountain lion,
  bighorn sheep and a tree frog.
- **Ocean and polar mammals (16)** — beluga, blue, minke, sperm, pilot, right, sei
  and Risso's whales, striped dolphin, harbor porpoise, harbor, harp, gray,
  bearded, leopard and Weddell seals.
- **Insects and reptiles (6)** — cicada, wasp, bumblebee, katydid, cobra and gecko,
  alongside the beetle, dragonfly, fly, mosquito and butterfly above.
- **Synthesized sounds (89)** — fictional creatures, prehistoric animals, vehicles,
  household objects, weather and the Easter eggs below. All are original CC0
  effects made for Biflok.

## Easter eggs

These 32 were invented for Biflok and synthesized from scratch, so they carry no
recording licence. Ask for them the same way as an animal: "play a coin sound",
"what does a modem sound like?".

| Sound | What you hear |
| --- | --- |
| alarm clock | five impatient beeps |
| banshee | a rising and falling wail |
| black hole | grinding rumble that falls away |
| boing | a springy cartoon boing |
| camera | shutter click, wind-on whirr, second click and the film advance |
| cash register | ding, drawer rumble, clack and a second ding |
| clock chime | a five-note bell chime |
| coin | two rising square blips, the arcade coin sound |
| dial up modem | alternating modem tones with a hiss, then handshake warble |
| doorbell | the two-note ding-dong |
| game over | descending square notes, the losing jingle |
| genie | a puff of smoke into a shimmering chord |
| gnome | three giggles and a sparkle |
| hoverboard | low humming whirr that wobbles |
| jackalope | two hops and a squeak |
| jetpack | roaring thrust with a rising whine |
| kazoo | three buzzy kazoo notes |
| level up | four ascending bell notes with a sparkle |
| minotaur | a low, angry bellow |
| powerup | rising arcade arpeggio ending in a sweep |
| ray gun | two descending zaps with a burst of static |
| rimshot | ba-dum-tss |
| slide whistle | the whistle that slides down |
| sonar | a ping with two fading echoes |
| squeaky toy | three bright squeaks |
| supernova | a deep boom into a high shimmer |
| telephone | two bursts of the old dual-tone ring |
| teleport | rising sweep into a shimmer |
| theremin | wobbly gliding tones |
| time machine | rushing whoosh under a two-note chime |
| typewriter | six key clacks and a carriage bell |
| vinyl scratch | a record scratch and a hiss |

The older Easter eggs still work: alien, Bigfoot, dragon, baby dragon, ghost,
unicorn, yeti, kraken, mermaid, phoenix, griffin, goblin, goblin king, troll, elf,
fairy, giant, wizard, witch, vampire, werewolf, zombie, monster, sea
monster, pirate, knight, princess, superhero, santa, snowman, robot, magic wand,
rubber duck, dinosaur, pterodactyl, stegosaurus, triceratops, velociraptor,
mammoth, airplane, helicopter, train, truck, race car, motorcycle, fire engine,
rocket, spaceship, computer, toaster, videogame, rain, thunder and a fart.

## Other documented categories

The [2019 Google Home community thread](https://www.reddit.com/r/googlehome/comments/bkkag6/)
reports sounds for alien, Bigfoot or Sasquatch, dragon, ghost, unicorn and yeti.
Biflok includes independently made effects for all six. The same thread lists
musical instruments, and a [2018 Google Home demonstration](https://www.youtube.com/watch?v=c4sCBpJiClo)
documents vehicle sounds as a separate group. Biflok has no instrument clips and
does not aim for parity there; its vehicle clips are listed above. Google publishes
its current [ambient sound commands](https://support.google.com/googlehome/answer/7364558)
separately. Those lists are outside the 113-subject count above.
