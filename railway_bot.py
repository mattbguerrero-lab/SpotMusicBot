#!/usr/bin/env python3

import discord
from discord.ext import commands
import asyncio
import yt_dlp
import spotipy
from spotipy.oauth2 import SpotifyClientCredentials
import logging
import os
import re
from collections import deque

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Bot configuration
intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

# Get command prefix from environment or use default
command_prefix = os.getenv('COMMAND_PREFIX', '!')

bot = commands.Bot(
    command_prefix=command_prefix,
    intents=intents,
    case_insensitive=True,
    help_command=None
)

# Guild-specific queues (max 12 songs per guild)
music_queues = {}
user_playlists = {}  # Store user playlists
MAX_QUEUE_SIZE = 12
MAX_PLAYLIST_SIZE = 50

class Song:
    def __init__(self, url, title, duration=0, thumbnail="", webpage_url="", requester=None):
        self.url = url
        self.title = title
        self.duration = duration
        self.thumbnail = thumbnail
        self.webpage_url = webpage_url
        self.requester = requester

    def to_dict(self):
        """Convert song to dictionary for playlist storage"""
        return {
            'title': self.title,
            'url': self.url,
            'duration': self.duration,
            'thumbnail': self.thumbnail,
            'webpage_url': self.webpage_url
        }

    @classmethod
    def from_dict(cls, data, requester=None):
        """Create song from dictionary"""
        return cls(
            url=data['url'],
            title=data['title'],
            duration=data.get('duration', 0),
            thumbnail=data.get('thumbnail', ''),
            webpage_url=data.get('webpage_url', ''),
            requester=requester
        )

class MusicQueue:
    def __init__(self):
        self.queue = deque()
        self.current_song = None
        self.is_playing = False
    
    def add_song(self, song):
        if len(self.queue) >= MAX_QUEUE_SIZE:
            return False
        self.queue.append(song)
        return True
    
    def add_songs(self, songs):
        """Add multiple songs, return number added and number rejected"""
        added = 0
        rejected = 0
        for song in songs:
            if self.add_song(song):
                added += 1
            else:
                rejected += 1
        return added, rejected
    
    def get_next_song(self):
        if self.queue:
            return self.queue.popleft()
        return None
    
    def skip_current(self):
        self.current_song = None
    
    def get_queue_list(self):
        return list(self.queue)

class UserPlaylist:
    def __init__(self, name, owner_id):
        self.name = name
        self.owner_id = owner_id
        self.songs = []
    
    def add_song(self, song):
        if len(self.songs) >= MAX_PLAYLIST_SIZE:
            return False
        self.songs.append(song.to_dict())
        return True
    
    def remove_song(self, index):
        if 0 <= index < len(self.songs):
            return self.songs.pop(index)
        return None
    
    def get_songs(self, requester):
        """Get songs as Song objects with requester"""
        return [Song.from_dict(song_data, requester) for song_data in self.songs]

# Initialize Spotify with environment variables
spotify = None
try:
    client_id = os.getenv('SPOTIPY_CLIENT_ID')
    client_secret = os.getenv('SPOTIPY_CLIENT_SECRET')
    
    if client_id and client_secret:
        client_credentials_manager = SpotifyClientCredentials(
            client_id=client_id,
            client_secret=client_secret
        )
        spotify = spotipy.Spotify(client_credentials_manager=client_credentials_manager)
        logger.info("Spotify initialized successfully")
    else:
        logger.warning("Spotify credentials not found in environment variables")
except Exception as e:
    logger.error(f"Failed to initialize Spotify: {e}")

def is_url(query):
    """Check if the query is a URL"""
    url_pattern = re.compile(
        r'^https?://'  # http:// or https://
        r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+[A-Z]{2,6}\.?|'  # domain...
        r'localhost|'  # localhost...
        r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'  # ...or ip
        r'(?::\d+)?'  # optional port
        r'(?:/?|[/?]\S+)$', re.IGNORECASE)
    return url_pattern.match(query) is not None

def is_spotify_playlist(url):
    """Check if URL is a Spotify playlist"""
    return 'spotify.com/playlist' in url or 'open.spotify.com/playlist' in url

def is_youtube_playlist(url):
    """Check if URL is a YouTube playlist"""
    return 'youtube.com/playlist' in url or 'youtu.be/playlist' in url or 'list=' in url

async def get_spotify_playlist_tracks(playlist_url):
    """Extract tracks from Spotify playlist"""
    if not spotify:
        return []
    
    try:
        # Extract playlist ID from URL
        playlist_id = playlist_url.split('/')[-1].split('?')[0]
        
        tracks = []
        results = spotify.playlist_tracks(playlist_id, limit=50)
        
        if results and 'items' in results:
            for item in results['items']:
                if item and item.get('track') and item['track'].get('name'):
                    track = item['track']
                    artist = track['artists'][0]['name'] if track.get('artists') else 'Unknown'
                    title = track['name']
                    tracks.append(f"{artist} {title}")
        
        logger.info(f"Found {len(tracks)} tracks in Spotify playlist")
        return tracks
    except Exception as e:
        logger.error(f"Failed to get Spotify playlist: {e}")
        return []

async def get_youtube_playlist_tracks(playlist_url):
    """Extract tracks from YouTube playlist"""
    ytdl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
    }
    
    try:
        ytdl = yt_dlp.YoutubeDL(ytdl_opts)
        data = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: ytdl.extract_info(playlist_url, download=False)
        )
        
        tracks = []
        if data and 'entries' in data:
            for entry in data['entries'][:MAX_PLAYLIST_SIZE]:  # Limit playlist size
                if entry and entry.get('title'):
                    tracks.append(entry['title'])
        
        logger.info(f"Found {len(tracks)} tracks in YouTube playlist")
        return tracks
    except Exception as e:
        logger.error(f"Failed to get YouTube playlist: {e}")
        return []

def search_spotify(query):
    """Search Spotify for enhanced YouTube query"""
    if not spotify or is_url(query):
        return query
        
    try:
        results = spotify.search(q=query, type='track', limit=1)
        
        if results and 'tracks' in results and results['tracks']['items']:
            track = results['tracks']['items'][0]
            artist = track['artists'][0]['name']
            title = track['name']
            enhanced_query = f"{artist} {title}"
            logger.info(f"Found on Spotify: {enhanced_query}")
            return enhanced_query
    except Exception as e:
        logger.error(f"Spotify search failed: {e}")
        
    return query

async def search_youtube(query):
    """Search YouTube for audio or extract from URL"""
    ytdl_opts = {
        'format': 'bestaudio/best',
        'quiet': True,
        'no_warnings': True,
        'source_address': '0.0.0.0',
        'socket_timeout': 30,
    }
    
    ytdl = yt_dlp.YoutubeDL(ytdl_opts)
    
    try:
        if is_url(query):
            # Direct URL processing
            search_query = query
            logger.info(f"Processing URL: {query}")
        else:
            # Search query processing
            spotify_query = search_spotify(query)
            search_query = f"ytsearch:{spotify_query}"
            logger.info(f"Searching YouTube: {search_query}")
        
        data = await asyncio.get_event_loop().run_in_executor(
            None, 
            lambda: ytdl.extract_info(search_query, download=False)
        )
        
        if data:
            # Handle direct URL vs search results
            if 'entries' in data and data['entries']:
                entry = data['entries'][0]
            else:
                entry = data
                
            return {
                'url': entry['url'],
                'title': entry.get('title', 'Unknown'),
                'duration': entry.get('duration', 0),
                'thumbnail': entry.get('thumbnail', ''),
                'webpage_url': entry.get('webpage_url', '')
            }
            
    except Exception as e:
        logger.error(f"YouTube search/processing failed: {e}")
        
    return None

def get_guild_queue(guild_id):
    """Get or create music queue for guild"""
    if guild_id not in music_queues:
        music_queues[guild_id] = MusicQueue()
    return music_queues[guild_id]

def get_user_playlists(user_id):
    """Get user's playlists"""
    if user_id not in user_playlists:
        user_playlists[user_id] = {}
    return user_playlists[user_id]

async def play_next_song(ctx):
    """Play the next song in the queue"""
    guild_queue = get_guild_queue(ctx.guild.id)
    
    if not ctx.voice_client:
        logger.warning("No voice client available")
        return
    
    next_song = guild_queue.get_next_song()
    if not next_song:
        guild_queue.is_playing = False
        await ctx.send("🎵 Queue is empty! Add more songs with `!play`")
        return
    
    guild_queue.current_song = next_song
    guild_queue.is_playing = True
    
    try:
        # Create audio source
        source = discord.FFmpegPCMAudio(
            next_song.url,
            before_options='-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5',
            options='-vn'
        )
        
        # Play with callback to handle song completion
        def after_playing(error):
            if error:
                logger.error(f'Player error: {error}')
            else:
                logger.info('Song finished playing')
            
            # Schedule next song
            future = asyncio.run_coroutine_threadsafe(play_next_song(ctx), bot.loop)
            try:
                future.result(timeout=5)
            except Exception as e:
                logger.error(f"Error playing next song: {e}")
        
        ctx.voice_client.play(source, after=after_playing)
        
        # Send now playing embed
        embed = discord.Embed(
            title="🎵 Now Playing",
            description=f"**{next_song.title}**",
            color=0x1DB954
        )
        
        if next_song.duration:
            minutes = next_song.duration // 60
            seconds = next_song.duration % 60
            embed.add_field(name="Duration", value=f"{minutes}:{seconds:02d}", inline=True)
            
        if next_song.requester:
            embed.add_field(name="Requested by", value=next_song.requester.mention, inline=True)
        
        if next_song.thumbnail:
            embed.set_thumbnail(url=next_song.thumbnail)

        await ctx.send(embed=embed)
        logger.info(f"Now playing: {next_song.title}")
        
    except Exception as e:
        logger.error(f"Playback failed: {e}")
        await ctx.send(f"❌ Playback failed: {str(e)}")
        await play_next_song(ctx)

@bot.event
async def on_ready():
    logger.info(f'{bot.user} has connected to Discord!')
    logger.info(f'Bot is in {len(bot.guilds)} guilds')
    logger.info(f'Command prefix: {command_prefix}')
    print(f'Enhanced Music Bot is ready! Connected as {bot.user}')
    print(f'Command prefix: {command_prefix}')

@bot.command()
async def play(ctx, *, query):
    """Add a song/playlist to the queue and play if nothing is playing"""
    if not ctx.author.voice:
        await ctx.send("You need to be in a voice channel to play music!")
        return
        
    channel = ctx.author.voice.channel
    guild_queue = get_guild_queue(ctx.guild.id)
    
    # Connect to voice channel
    if not ctx.voice_client:
        try:
            await channel.connect(timeout=15.0)
            logger.info(f"Connected to voice channel: {channel.name}")
            await asyncio.sleep(1)
        except Exception as e:
            logger.error(f"Failed to connect to voice: {e}")
            await ctx.send("Failed to connect to voice channel!")
            return
    elif ctx.voice_client.channel != channel:
        try:
            await ctx.voice_client.move_to(channel)
            logger.info(f"Moved to voice channel: {channel.name}")
            await asyncio.sleep(1)
        except Exception as e:
            logger.error(f"Failed to move to voice channel: {e}")
            await ctx.send("Failed to move to voice channel!")
            return

    # Check if it's a playlist URL
    if is_spotify_playlist(query):
        await ctx.send(f"🎵 Loading Spotify playlist...")
        tracks = await get_spotify_playlist_tracks(query)
        
        if not tracks:
            await ctx.send("❌ Could not load Spotify playlist!")
            return
            
        # Process tracks with immediate playback
        first_song_processed = False
        songs_added = 0
        
        for track_query in tracks[:MAX_QUEUE_SIZE]:
            if len(guild_queue.queue) >= MAX_QUEUE_SIZE and guild_queue.is_playing:
                break
                
            song_info = await search_youtube(track_query)
            if song_info:
                song = Song(
                    url=song_info['url'],
                    title=song_info['title'],
                    duration=song_info['duration'],
                    thumbnail=song_info['thumbnail'],
                    webpage_url=song_info['webpage_url'],
                    requester=ctx.author
                )
                
                if guild_queue.add_song(song):
                    songs_added += 1
                    
                    if not first_song_processed and not guild_queue.is_playing:
                        first_song_processed = True
                        await ctx.send(f"🎵 Starting playlist playback... (Loading {len(tracks)} total songs)")
                        await play_next_song(ctx)
        
        if guild_queue.is_playing and songs_added > 1:
            await ctx.send(f"➕ Added {songs_added} songs from Spotify playlist to queue!")
        elif not first_song_processed:
            await ctx.send("❌ Could not find any playable songs in playlist!")
        
        return
    
    elif is_youtube_playlist(query):
        await ctx.send(f"🎵 Loading YouTube playlist...")
        tracks = await get_youtube_playlist_tracks(query)
        
        if not tracks:
            await ctx.send("❌ Could not load YouTube playlist!")
            return
            
        # Process tracks with immediate playback
        first_song_processed = False
        songs_added = 0
        
        for track_query in tracks[:MAX_QUEUE_SIZE]:
            if len(guild_queue.queue) >= MAX_QUEUE_SIZE and guild_queue.is_playing:
                break
                
            song_info = await search_youtube(track_query)
            if song_info:
                song = Song(
                    url=song_info['url'],
                    title=song_info['title'],
                    duration=song_info['duration'],
                    thumbnail=song_info['thumbnail'],
                    webpage_url=song_info['webpage_url'],
                    requester=ctx.author
                )
                
                if guild_queue.add_song(song):
                    songs_added += 1
                    
                    if not first_song_processed and not guild_queue.is_playing:
                        first_song_processed = True
                        await ctx.send(f"🎵 Starting playlist playback... (Loading {len(tracks)} total songs)")
                        await play_next_song(ctx)
        
        if guild_queue.is_playing and songs_added > 1:
            await ctx.send(f"➕ Added {songs_added} songs from YouTube playlist to queue!")
        elif not first_song_processed:
            await ctx.send("❌ Could not find any playable songs in playlist!")
        
        return

    # Single song processing
    if len(guild_queue.queue) >= MAX_QUEUE_SIZE and guild_queue.is_playing:
        await ctx.send(f"❌ Queue is full! Maximum {MAX_QUEUE_SIZE} songs allowed. Use `!skip` or wait for songs to finish.")
        return

    await ctx.send(f"🔍 Searching for: **{query}**")
    
    # Search for the song
    song_info = await search_youtube(query)
    
    if not song_info:
        await ctx.send("❌ Could not find that song!")
        return

    # Create song object
    song = Song(
        url=song_info['url'],
        title=song_info['title'],
        duration=song_info['duration'],
        thumbnail=song_info['thumbnail'],
        webpage_url=song_info['webpage_url'],
        requester=ctx.author
    )
    
    # Add to queue
    if guild_queue.is_playing:
        if guild_queue.add_song(song):
            embed = discord.Embed(
                title="➕ Added to Queue",
                description=f"**{song.title}**",
                color=0x00FF00
            )
            embed.add_field(name="Position in queue", value=f"{len(guild_queue.queue)}", inline=True)
            embed.add_field(name="Requested by", value=ctx.author.mention, inline=True)
            
            if song.thumbnail:
                embed.set_thumbnail(url=song.thumbnail)
                
            await ctx.send(embed=embed)
        else:
            await ctx.send(f"❌ Queue is full! Maximum {MAX_QUEUE_SIZE} songs allowed.")
    else:
        # Start playing immediately
        guild_queue.add_song(song)
        await play_next_song(ctx)

@bot.command()
async def playlist(ctx, action=None, playlist_name=None, *, song_query=None):
    """Manage user playlists"""
    user_playlists_dict = get_user_playlists(ctx.author.id)
    
    if not action:
        embed = discord.Embed(
            title="🎵 Playlist Commands",
            description="Manage your personal playlists:",
            color=0x1DB954
        )
        embed.add_field(name="!playlist create <name>", value="Create a new playlist", inline=False)
        embed.add_field(name="!playlist add <name> <song>", value="Add song to playlist", inline=False)
        embed.add_field(name="!playlist remove <name> <#>", value="Remove song by number", inline=False)
        embed.add_field(name="!playlist list [name]", value="List playlists or songs in playlist", inline=False)
        embed.add_field(name="!playlist load <name>", value="Load playlist to queue", inline=False)
        embed.add_field(name="!playlist delete <name>", value="Delete a playlist", inline=False)
        await ctx.send(embed=embed)
        return
    
    action = action.lower()
    
    if action == "create":
        if not playlist_name:
            await ctx.send("❌ Please provide a playlist name! Usage: `!playlist create <name>`")
            return
        
        if playlist_name in user_playlists_dict:
            await ctx.send(f"❌ Playlist '{playlist_name}' already exists!")
            return
        
        user_playlists_dict[playlist_name] = UserPlaylist(playlist_name, ctx.author.id)
        await ctx.send(f"✅ Created playlist: **{playlist_name}**")
    
    elif action == "add":
        if not playlist_name or not song_query:
            await ctx.send("❌ Usage: `!playlist add <playlist_name> <song>`")
            return
        
        if playlist_name not in user_playlists_dict:
            await ctx.send(f"❌ Playlist '{playlist_name}' not found!")
            return
        
        playlist = user_playlists_dict[playlist_name]
        
        await ctx.send(f"🔍 Searching for: **{song_query}**")
        song_info = await search_youtube(song_query)
        
        if not song_info:
            await ctx.send("❌ Could not find that song!")
            return
        
        song = Song(
            url=song_info['url'],
            title=song_info['title'],
            duration=song_info['duration'],
            thumbnail=song_info['thumbnail'],
            webpage_url=song_info['webpage_url'],
            requester=ctx.author
        )
        
        if playlist.add_song(song):
            await ctx.send(f"➕ Added **{song.title}** to playlist '{playlist_name}'")
        else:
            await ctx.send(f"❌ Playlist is full! Maximum {MAX_PLAYLIST_SIZE} songs allowed.")
    
    elif action == "load":
        if not playlist_name:
            await ctx.send("❌ Please specify a playlist name! Usage: `!playlist load <name>`")
            return
        
        if playlist_name not in user_playlists_dict:
            await ctx.send(f"❌ Playlist '{playlist_name}' not found!")
            return
        
        if not ctx.author.voice:
            await ctx.send("You need to be in a voice channel to load a playlist!")
            return
        
        playlist = user_playlists_dict[playlist_name]
        
        if not playlist.songs:
            await ctx.send(f"Playlist '{playlist_name}' is empty!")
            return
        
        guild_queue = get_guild_queue(ctx.guild.id)
        songs_to_add = playlist.get_songs(ctx.author)
        
        # Connect to voice if needed
        channel = ctx.author.voice.channel
        if not ctx.voice_client:
            try:
                await channel.connect(timeout=15.0)
                await asyncio.sleep(1)
            except Exception as e:
                await ctx.send("Failed to connect to voice channel!")
                return
        
        # Add songs to queue with immediate playback
        if guild_queue.is_playing:
            added, rejected = guild_queue.add_songs(songs_to_add)
            await ctx.send(f"➕ Loaded playlist '{playlist_name}': {added} songs added to queue!")
        else:
            # Add first song and start playing immediately
            if songs_to_add:
                guild_queue.add_song(songs_to_add[0])
                await ctx.send(f"🎵 Starting playlist: **{playlist_name}** ({len(songs_to_add)} songs)")
                await play_next_song(ctx)
                
                # Add remaining songs in background
                if len(songs_to_add) > 1:
                    added, rejected = guild_queue.add_songs(songs_to_add[1:])

@bot.command()
async def skip(ctx):
    """Skip the current song"""
    if not ctx.voice_client or not ctx.voice_client.is_playing():
        await ctx.send("❌ Nothing is currently playing!")
        return
    
    guild_queue = get_guild_queue(ctx.guild.id)
    
    if guild_queue.current_song:
        skipped_song = guild_queue.current_song.title
        ctx.voice_client.stop()
        await ctx.send(f"⏭️ Skipped: **{skipped_song}**")
    else:
        await ctx.send("❌ No song to skip!")

@bot.command()
async def queue(ctx):
    """Show the current queue"""
    guild_queue = get_guild_queue(ctx.guild.id)
    
    embed = discord.Embed(title="🎵 Music Queue", color=0x1DB954)
    
    if guild_queue.current_song:
        embed.add_field(
            name="🎵 Now Playing", 
            value=f"**{guild_queue.current_song.title}**\nRequested by: {guild_queue.current_song.requester.mention}",
            inline=False
        )
    
    queue_list = guild_queue.get_queue_list()
    if queue_list:
        queue_text = ""
        for i, song in enumerate(queue_list, 1):
            line = f"{i}. **{song.title}**\n   Requested by: {song.requester.mention}\n\n"
            if len(queue_text + line) > 1024:
                queue_text += "...\n"
                break
            queue_text += line
        
        embed.add_field(name="📋 Up Next", value=queue_text, inline=False)
        embed.set_footer(text=f"Queue: {len(queue_list)}/{MAX_QUEUE_SIZE} songs")
    else:
        if not guild_queue.current_song:
            embed.description = "Queue is empty! Use `!play` to add songs."
        else:
            embed.add_field(name="📋 Up Next", value="Queue is empty!", inline=False)
    
    await ctx.send(embed=embed)

@bot.command()
async def stop(ctx):
    """Stop music and clear queue"""
    if ctx.voice_client:
        guild_queue = get_guild_queue(ctx.guild.id)
        guild_queue.queue.clear()
        guild_queue.current_song = None
        guild_queue.is_playing = False
        
        ctx.voice_client.stop()
        await ctx.voice_client.disconnect()
        await ctx.send("⏹️ Stopped music and cleared queue!")
        logger.info("Bot disconnected from voice")
    else:
        await ctx.send("Not connected to a voice channel!")

@bot.command()
async def pause(ctx):
    """Pause the current song"""
    if ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.pause()
        await ctx.send("⏸️ Paused!")
    else:
        await ctx.send("Nothing is currently playing!")

@bot.command()
async def resume(ctx):
    """Resume the paused song"""
    if ctx.voice_client and ctx.voice_client.is_paused():
        ctx.voice_client.resume()
        await ctx.send("▶️ Resumed!")
    else:
        await ctx.send("Nothing is currently paused!")

@bot.command()
async def musichelp(ctx):
    """Show available commands"""
    embed = discord.Embed(
        title="🎵 Enhanced Music Bot Commands",
        description="Available commands:",
        color=0x1DB954
    )
    
    embed.add_field(
        name="**Music Playback**",
        value=f"`{command_prefix}play <song/URL/playlist>` - Play song or load playlist\n"
              f"`{command_prefix}skip` - Skip current song\n"
              f"`{command_prefix}queue` - Show current queue\n"
              f"`{command_prefix}pause` - Pause current song\n"
              f"`{command_prefix}resume` - Resume playback\n"
              f"`{command_prefix}stop` - Stop and disconnect",
        inline=False
    )
    
    embed.add_field(
        name="**Personal Playlists**",
        value=f"`{command_prefix}playlist` - Show playlist commands\n"
              f"`{command_prefix}playlist create <name>` - Create playlist\n"
              f"`{command_prefix}playlist add <name> <song>` - Add to playlist\n"
              f"`{command_prefix}playlist load <name>` - Load playlist to queue",
        inline=False
    )
    
    embed.set_footer(text=f"Queue limit: {MAX_QUEUE_SIZE} songs | Playlist limit: {MAX_PLAYLIST_SIZE} songs")
    
    await ctx.send(embed=embed)

def main():
    token = os.getenv('DISCORD_BOT_TOKEN')
    
    if not token:
        logger.error("DISCORD_BOT_TOKEN not found in environment variables!")
        print("Error: DISCORD_BOT_TOKEN not found in environment variables!")
        return
    
    try:
        print("Starting Enhanced Discord Music Bot for Railway...")
        print(f"Command prefix: {command_prefix}")
        bot.run(token)
    except Exception as e:
        logger.error(f"Bot failed to start: {e}")
        print(f"Error starting bot: {e}")

if __name__ == "__main__":
    main()