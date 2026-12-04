import { useEffect, useState } from 'react';
import { BusEventType, ChatCustomElement, CornersType, UserType } from '@carbon/ai-chat';
import './App.scss';
import { Column, Content, Grid, Theme } from '@carbon/react';
import { buildFeedbackPayload } from '../responseMapper.js';
import { customSendMessage } from './customSendMessage.jsx';
import HeaderNav from './HeaderNav.jsx';
import FeedbackPage from './FeedbackPage.jsx';
import PerformancePage from './PerformancePage.jsx';
import { renderUserDefinedResponse } from './renderUserDefinedResponse.jsx';
import SourcesPage from './SourcesPage.jsx';

const WELCOME_MESSAGE =
  'Hi, I am the IBM Power Sales Manual Assistant. Ask me about IBM Power servers - features, activations, specifications and lifecycle dates. Answers come from the IBM Sales Manuals, with a link to the source page. Broader questions (for example "Why is PowerVM different from VMware?") are answered from the IBM Power learning notes and the announcement letters, with a link to the matching lesson in the learning app.';

const EXAMPLE_QUESTIONS = [
  'What are the key features of the IBM Power E1180?',
  'When is the IBM Power E980 withdrawn from marketing?',
  'What processor activation features are available for the IBM Power S1022?',
];

const BOT_PROFILE = {
  id: 'assistant',
  nickname: 'Sales Manual Assistant',
  user_type: UserType.BOT,
};

const layout = { corners: CornersType.SQUARE, hasContentMaxWidth: false };
const header = { title: 'Ask about IBM Power servers', hideMinimizeButton: true };
const messaging = { customSendMessage };

// Thumbs up/down: send once the user submits. A failure here must never disturb the chat.
function onFeedback(event) {
  const payload = buildFeedbackPayload(event);
  if (!payload) return;
  fetch('/api/feedback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }).catch(() => {});
}

function onAfterRender(instance) {
  instance.on({ type: BusEventType.FEEDBACK, handler: onFeedback });
  instance.messaging.addMessage({
    output: {
      generic: [
        { response_type: 'text', text: WELCOME_MESSAGE },
        {
          response_type: 'option',
          title: 'Try one of these:',
          options: EXAMPLE_QUESTIONS.map((q) => ({
            label: q,
            value: { input: { text: q } },
          })),
        },
      ],
    },
    message_options: { response_user_profile: BOT_PROFILE },
  });
}

const VIEWS = { '#/sources': 'sources', '#/performance': 'performance', '#/feedback': 'feedback' };
const currentView = () => VIEWS[window.location.hash] || 'chat';

function onNewChat() {
  window.location.hash = '#/';
  window.location.reload();
}

function App() {
  const [view, setView] = useState(currentView);

  useEffect(() => {
    const onHashChange = () => setView(currentView());
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  return (
    <Theme theme="white">
      <Content id="main-content">
        <Grid fullWidth className="chat-page-grid">
          <Column sm={4} md={8} lg={16}>
            <Theme theme="g90">
              <HeaderNav view={view} onNewChat={onNewChat} />
            </Theme>
          </Column>
          {view === 'sources' && (
            <Column sm={4} md={8} lg={16}>
              <SourcesPage />
            </Column>
          )}
          {view === 'performance' && (
            <Column sm={4} md={8} lg={16}>
              <PerformancePage />
            </Column>
          )}
          {view === 'feedback' && (
            <Column sm={4} md={8} lg={16}>
              <FeedbackPage />
            </Column>
          )}
          {/* Chat stays mounted while on Sources so the conversation is kept. */}
          <Column sm={4} md={8} lg={16} hidden={view !== 'chat'}>
            <div className="chat-container">
              <ChatCustomElement
                className="fullScreen"
                messaging={messaging}
                header={header}
                layout={layout}
                openChatByDefault={true}
                onAfterRender={onAfterRender}
                renderUserDefinedResponse={renderUserDefinedResponse}
              />
            </div>
          </Column>
        </Grid>
      </Content>
    </Theme>
  );
}

export default App;
