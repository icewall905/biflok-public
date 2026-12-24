// The person panels every console page renders: one set, for your own pages and for an
// administrator looking at one person. Each takes a `scope`.
export { ActivityList, ActivityPanels, JobsList } from "./activity";
export { Instructions, KnowledgePanels, Memories, MemoryEditForm, Suggestions, type Memory } from "./knowledge";
export { NotificationsEditor, type Channel, type ChannelKind } from "./notifications-editor";
export { PreferencesForm, type PreferenceValues } from "./preferences-form";
export { appliesTo, isAdmin, personPath, type PersonPanelProps, type PersonScope } from "./scope";
